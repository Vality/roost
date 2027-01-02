"""Configuration for a Roost (roost.yaml). Pydantic models + loader + defaults."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator


class ProviderConfig(BaseModel):
    """An LLM endpoint. `kind` is `openai` or `anthropic`; base_url + api_key."""

    kind: str = "openai"
    base_url: str = "http://127.0.0.1:4000"
    api_key: str | None = None  # falls back to env ROOST_API_KEY / OPENAI/ANTHROPIC vars
    api_key_env: str | None = None
    default: bool = False
    context_size: int = 32768
    max_output_tokens: int = 2048
    extra_headers: dict[str, str] = Field(default_factory=dict)
    # per-request timeout in seconds for this provider (None = the HTTP client default).
    # A timeout is treated like a provider error, so a hung primary falls through to
    # the route's fallbacks instead of stalling the activation.
    request_timeout: float | None = None
    # extra JSON fields merged into every chat-completions payload for this provider
    # (e.g. {"chat_template_kwargs": {"enable_thinking": false}} to turn off a local
    # reasoning model's thinking, or vendor-specific options). Top-level keys here win.
    extra_body: dict[str, Any] = Field(default_factory=dict)
    # read the endpoint's served context window (`max_model_len` / `max_input_tokens`)
    # from GET {base_url}/v1/models at start and use it as `context_size`. Off by
    # default: a huge advertised cloud limit (e.g. 1M) would blow up the prompt budget.
    # Built for local vLLM endpoints whose window changes across restarts (8k -> 32k).
    context_auto: bool = False
    # stream the chat-completions response (SSE) instead of waiting for the whole body.
    # Lets the harness watch the generated text as it arrives and stop a model that has
    # fallen into a repetition loop mid-generation (a local endpoint stops generating
    # when the client closes the stream) — e.g. a 1024-token degenerate turn that
    # would otherwise burn a few minutes of decode. Off by default: cloud endpoints
    # return complete responses and their parsers may shape streamed tool calls
    # differently.
    stream: bool = False
    # stop a streamed generation once its text loops (see `health.loop_reason`).
    # Only meaningful with `stream: true`.
    loop_stop: bool = True

    def resolved_key(self) -> str:
        if self.api_key:
            return self.api_key
        if self.api_key_env and os.environ.get(self.api_key_env):
            return os.environ[self.api_key_env]
        for env in ("ROOST_API_KEY", "LITELLM_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_AUTH_TOKEN",
                    "ANTHROPIC_API_KEY"):
            if os.environ.get(env):
                return os.environ[env]
        return "sk-local"


class ModelRoute(BaseModel):
    """How a model id maps to a provider. `model` is the request model id.

    `fallbacks` is an ordered list of `provider/model` (or `provider` + route name)
    targets to try when the primary provider fails with a ProviderError — e.g. a
    local node as primary with a cloud endpoint as the fallback.
    """

    provider: str
    model: str
    fallbacks: list[str] = Field(default_factory=list)


class BudgetConfig(BaseModel):
    # default prompt budget = prompt_budget_pct of context_size
    prompt_budget_pct: float = 0.70
    prompt_budget_tokens: int | None = None
    # hard ceiling for the prompt budget on a very large advertised context (e.g. a
    # 1M-token endpoint): budget = min(pct * context_size, max_prompt_tokens). A room
    # does not need a 700k-token prompt, and on a local endpoint a huge prompt costs
    # prefill time on every activation. None = no extra cap.
    max_prompt_tokens: int | None = None
    # share of the budget reserved for rolling summaries
    summaries_pct: float = 0.12
    # share reserved for the bird's own notes
    notes_pct: float = 0.08
    # max share of the local-context budget the verbatim (recent) zone may take
    recent_pct: float = 0.30
    # when the verbatim zone overflows, how many recent messages stay verbatim
    keep_verbatim: int = 20
    # share of the budget reserved for the bird's own recent turns ("your recent turns")
    turn_digest_pct: float = 0.06
    # how many of the bird's previous activations to show as a digest (0 = off: the
    # prompt is exactly as without turn digests)
    turn_digest_turns: int = 3


class MemoryConfig(BaseModel):
    half_life_hours: float = 168.0  # 7 days
    access_boost: float = 0.15
    evict_threshold: float = 0.08
    embed_provider: str = "hash"  # hash | openai | none
    embed_model: str = "text-embedding-3-small"
    embed_dim: int = 256
    default_importance: float = 0.5
    recall_limit: int = 8
    # auto aging runs when recall or memory tools are used
    prune_on_recall: bool = True


class SummaryConfig(BaseModel):
    # buckets and their period length in seconds
    buckets: dict[str, int] = Field(default_factory=lambda: {
        "hour": 3600, "day": 86400, "week": 604800, "month": 2592000, "year": 31536000,
    })
    enabled: bool = True
    # how often the scheduler rebuilds summaries
    interval_seconds: int = 300
    max_chars: int = 2000


class SandboxConfig(BaseModel):
    profile: str = "bwrap"  # none | bwrap | nspawn | host | user | desktop
    timeout_seconds: int = 30
    max_output_chars: int = 12000
    network: bool = False  # allow network in the sandbox
    nspawn_image: str | None = None
    host_user: str | None = None
    # `user` profile: the OS account (collectively owned by the birds) that shell
    # commands run as via `sudo -n -u <user>`; a bird may override with `os_user`.
    user: str | None = None
    # `desktop` profile: a virtual X display via Xvfb/xvfb-run; optionally expose a
    # VNC server on localhost (x11vnc) when installed.
    desktop_screen: str = "1280x800x24"
    # Disable GLX on the Xvfb screen (`-extension GLX`). On hosts with an NVIDIA EGL
    # stack Xvfb aborts at teardown (libEGL_nvidia.so -> swrast_dri) and xvfb-run
    # exits 1 even though the command succeeded; turning GLX off avoids the crash.
    desktop_no_glx: bool = True
    desktop_vnc: bool = True
    desktop_vnc_port: int = 5900
    workdir_root: str = "/var/tmp/roost-sandbox"
    # host paths bound into the bwrap/nspawn sandbox at the same path (read-write),
    # e.g. a shared bare git repo that birds push review branches to and fetch from
    bind_paths: list[str] = Field(default_factory=list)


class ClassifierConfig(BaseModel):
    enabled: bool = True
    model: str | None = None  # None -> room's classifier_model or default model
    # if the classifier cannot be reached, deny (fail closed)
    fail_closed: bool = True
    # tool names or categories that must pass the classifier before they run
    # (defaults: the shell/write tools and any MCP call)
    gate_tools: list[str] = Field(default_factory=lambda: ["shell", "write_file", "edit_file",
                                                            "bgtask_start", "ssh_run", "mcp_call"])
    max_context_chars: int = 2000
    # output budget for the classifier call. Reasoning models spend most of a small
    # budget thinking and return no JSON; when the reply is empty the classifier
    # retries once with `max_tokens_retry`.
    max_tokens: int = 160
    max_tokens_retry: int = 1024
    # when true the classifier may add a "discovery hint" about a tool the agent
    # overlooked; it is delivered on the agent's next activation (max one per turn)
    hints_enabled: bool = True


class RetentionConfig(BaseModel):
    max_log_bytes: int = 4 * 1024**3  # ~4 GiB
    retention_days: int | None = None
    prune_batch: int = 200


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8787
    token: str | None = None
    token_env: str = "ROOST_TOKEN"
    # a second env var that may hold the operator key
    operator_key_env: str = "ROOST_OPERATOR_KEY"
    cors_origins: list[str] = Field(default_factory=lambda: ["*"])
    # rate limit for mutating HTTP requests per caller (per minute); 0 disables it.
    # Keyed by identity name, falling back to client host for anonymous callers.
    rate_limit_per_minute: int = 120
    # login attempts are limited separately (bursts of password checks)
    login_rate_per_minute: int = 20

    def resolved_token(self) -> str | None:
        return self.token or os.environ.get(self.token_env)


class McpServerConfig(BaseModel):
    name: str
    transport: str = "stdio"  # stdio | sse | streamable-http
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    url: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    purpose: str = ""
    enabled: bool = True


class ChannelConfigModel(BaseModel):
    id: str
    name: str | None = None
    cwd: str | None = None
    description: str = ""
    # optional workspace this channel's birds act in (see WorkspaceConfigModel)
    workspace: str | None = None

    def display_name(self) -> str:
        return self.name or self.id


class BirdConfigModel(BaseModel):
    id: str
    name: str | None = None
    # OS account to run this bird's shell as under the `user` sandbox profile
    # (None -> the roost-wide sandbox.user)
    os_user: str | None = None
    role: str = "member"
    prompt: str = ""
    channel: str = "general"
    # optional workspace this bird acts in (overrides its channel's workspace)
    workspace: str | None = None
    model: str | None = None
    thinking: str = "off"
    cwd: str | None = None
    tools: list[str] = Field(default_factory=lambda: ["*"])
    skills: list[str] = Field(default_factory=list)
    mcp: list[str] = Field(default_factory=list)
    permissions: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    nudge: dict[str, Any] = Field(default_factory=dict)
    max_output_tokens: int | None = None
    temperature: float | None = None

    @field_validator("id")
    @classmethod
    def _id_ok(cls, v: str) -> str:
        if not v or not all(c.isalnum() or c in "-_" for c in v):
            raise ValueError("bird id must be alphanumeric with - or _")
        return v

    def display_name(self) -> str:
        return self.name or self.id

    def allows(self, tool_name: str) -> bool:
        return "*" in self.tools or tool_name in self.tools

    def to_bird_config(self):
        from .models import BirdConfig
        return BirdConfig(
            id=self.id, name=self.display_name(), role=self.role, prompt=self.prompt, os_user=self.os_user,
            channel=self.channel, workspace=self.workspace, model=self.model, thinking=self.thinking, cwd=self.cwd,
            tools=self.tools, skills=self.skills, mcp=self.mcp, permissions=self.permissions,
            enabled=self.enabled, nudge=self.nudge, max_output_tokens=self.max_output_tokens,
            temperature=self.temperature,
        )


class RunConfig(BaseModel):
    """Scheduler/run-mode settings."""

    mode: str = "timer"  # timer | fast | alternating | time_blocked | concurrent
    default_interval_seconds: int = 45
    min_interval_seconds: float = 2.0  # floor for fast mode
    turn_seconds: int = 60  # time block per bird in time_blocked / alternating
    activation_seconds: int = 90  # per-activation time budget
    # hard cap on one model turn (seconds); a slow long-context endpoint can need more
    # than the old 180 s default (e.g. a 32k prefill on a local DeepSeek endpoint)
    turn_timeout_seconds: float = 180.0
    warning_seconds: float = 15.0  # inject expiry warning at this remaining time
    max_turns_per_activation: int = 16
    max_tool_calls_per_activation: int = 24
    concurrent_max: int = 3
    # in timer mode, seconds to wait between nudging birds that are due on the same tick
    # (0 = nudge them together). A local single-endpoint backend serialises concurrent
    # long prefills: three birds firing cold ~60k-token prompts on one tick pushed the
    # first turn past `turn_timeout_seconds` (seen 10:39-14:40 UTC 2026-12-23).
    nudge_stagger_seconds: float = 0.0
    cooldown_seconds: int = 300
    degenerate_threshold: float = 0.8
    degenerate_window: int = 4
    # anti-ping-pong guard for bird-to-bird @mention triggers. A chain deeper than
    # `mention_max_hops` is skipped, and a bird is not mention-triggered twice within
    # `mention_debounce_seconds` (the message still lands in the feed for its next
    # nudge). The defaults are the values that were hard-coded; raise them to allow
    # longer debates, lower them when the backend budget is tight (a 06:18-06:29 UTC
    # mention chain on the cloud model ran at 4 activations/min, ~1%/min quota).
    mention_max_hops: int = 4
    mention_debounce_seconds: float = 8.0


class AuthConfig(BaseModel):
    """Human identity/permissions (see roost.auth)."""

    # local OS account name -> role (used for ACP unix-socket peers)
    os_users: dict[str, str] = Field(default_factory=dict)
    # names that are created as admins at startup (optional; the first password
    # login on a fresh roost is already promoted to admin)
    admins: list[str] = Field(default_factory=list)
    # when true, HTTP requests with no credential are readers (viewer); always true
    # in practice — kept as an explicit knob for a future "open" mode
    default_role: str = "viewer"
    # whether `!login` is available over chat/ACP
    allow_login_command: bool = True
    # login throttling: failures before a name is locked out, and the lockout
    # window in seconds (exponential: lockout_seconds * 2^(failures - max_attempts))
    max_login_attempts: int = 5
    lockout_seconds: int = 30
    # session lifetime in seconds; 0 = no expiry (not recommended). Sessions are
    # also capped at `max_sessions` (oldest evicted).
    session_ttl_seconds: int = 12 * 3600
    max_sessions: int = 500
    # env var holding a bootstrap secret for the FIRST password enrolment on a
    # roost with a configured server token; empty = first login on an empty users
    # table is only promoted to admin when no server token is configured.
    bootstrap_secret_env: str = "ROOST_BOOTSTRAP_SECRET"


class ShiftConfig(BaseModel):
    """A named set of birds that are jointly active during a shift."""

    id: str
    name: str | None = None
    birds: list[str] = Field(default_factory=list)
    # how long this shift stays active when selected (seconds); 0 -> policy default
    length_seconds: int = 0
    # human-readable description / intent of this shift
    description: str = ""
    # for policy `scheduled`: the local hour (0-23) at which this shift begins
    # (its end is the next shift's start_hour; a single shift covers the day)
    start_hour: int | None = None
    # the UTC offset (hours, e.g. 1.0 for CET, -5.0 for EST) used for start_hour
    utc_offset_hours: float = 0.0

    def display_name(self) -> str:
        return self.name or self.id


class WorkspaceConfigModel(BaseModel):
    """A named project workspace: an isolated root plus its permissions and tools.

    A bird (or channel) may name a workspace; its file and shell tools then resolve
    paths and cwd against that workspace's root, its tool allowlist is intersected with
    the bird's, and its permission defaults (e.g. `write_outside_cwd`) are applied.
    Several workspaces let one roost work on multiple projects on the same host.
    """

    id: str
    name: str | None = None
    # filesystem root the workspace's tools are confined to (created if missing)
    root: str
    description: str = ""
    # optional per-workspace tool allowlist (None -> the bird's own allowlist)
    tools: list[str] | None = None
    # permission overrides applied to birds acting in this workspace
    permissions: dict[str, Any] = Field(default_factory=dict)
    # sandbox profile override for shell commands in this workspace (None -> roost)
    sandbox_profile: str | None = None
    # environment variables exposed to shell commands in this workspace
    env: dict[str, str] = Field(default_factory=dict)
    # optional model route override for birds acting in this workspace
    model: str | None = None

    @field_validator("id")
    @classmethod
    def _id_ok(cls, v: str) -> str:
        if not v or not all(c.isalnum() or c in "-_" for c in v):
            raise ValueError("workspace id must be alphanumeric with - or _")
        return v

    def display_name(self) -> str:
        return self.name or self.id


class ShiftsConfig(BaseModel):
    """Shift rotation across birds (home-inference friendly: one model set at a time)."""

    enabled: bool = False
    # rotate (fixed length) | vote (active shift votes at the end or on a tool call) |
    # election (all birds vote on their own model without communication, sequential loading) |
    # scheduled (time-of-day windows)
    policy: str = "rotate"
    shifts: list[ShiftConfig] = Field(default_factory=list)
    # rotation length for `rotate` (seconds), and the hint for the next shift when voting
    rotate_seconds: int = 3600
    # how many birds must call `shift_vote` to trigger a vote on demand (critical mass)
    vote_critical_mass: int = 2
    # voting window (seconds) before a vote closes on its own
    vote_window_seconds: int = 300
    # election: total span (seconds) allowed for everyone to vote, sequentially
    election_span_seconds: int = 7200
    # when true, only one model is loaded at a time in election mode (sequential)
    sequential_model_loading: bool = True

    def shift(self, sid: str) -> ShiftConfig | None:
        for s in self.shifts:
            if s.id == sid:
                return s
        return None


class SshConfig(BaseModel):
    """Borrowing SSH keys for remote commands (approval-gated)."""

    enabled: bool = False
    # named hosts the operator configured. keys are paths the bird user cannot read
    hosts: list[dict[str, Any]] = Field(default_factory=list)
    # approval granted via `ssh_approve` lasts this long (seconds) unless overridden
    default_approval_seconds: int = 600
    # command timeout (seconds) and max output chars
    timeout_seconds: int = 120
    max_output_chars: int = 8000


class BlogConfig(BaseModel):
    """Optional periodic blog entries, exported via a static-site generator."""

    enabled: bool = False
    # interval between encouraged posts (seconds); default weekly
    interval_seconds: int = 604800
    # directory where markdown posts are written
    output_dir: str = "blog-posts"
    # static-site generator command to run after an approved post is exported
    # (e.g. "hugo -s site", "mkdocs build", "npx eleventy"); may be empty
    generator_command: str | None = None
    # url where the published blog lives (shown to birds / in the prompt)
    site_url: str = ""
    # how long a bird can go without posting before being prompted
    grace_seconds: int = 86400


class BridgeConfig(BaseModel):
    """Chat-client bridge: mirror the roost into an IRC channel (stretch goal)."""

    enabled: bool = False
    kind: str = "irc"  # irc | telegram
    host: str = "127.0.0.1"
    port: int = 6667
    tls: bool = False
    nick_suffix: str = ""  # appended to each bird id for its IRC nick (e.g. "" -> "wren")
    nicks: dict[str, str] = Field(default_factory=dict)  # optional per-bird nick override
    relay_nick: str = "roost"  # the connection used for human/system feed lines
    # IRC channel -> roost channel id
    channels: dict[str, str] = Field(default_factory=lambda: {"#roost": "general"})
    allow_post: bool = True  # IRC users may post into the roost (as a member identity)
    allow_commands: bool = False  # if true, a leading `!` from IRC runs member-level roost commands
    max_line_chars: int = 400  # long messages are split into multiple PRIVMSGs
    reconnect_seconds: float = 5.0  # reconnect backoff base (doubles, capped at 60)
    # --- telegram kind (kind: telegram) ---
    token: str = ""  # BotFather token; env ROOST_TELEGRAM_TOKEN is read as a fallback
    api_base: str = "https://api.telegram.org"  # override for a local Bot API server / tests
    chat_ids: dict[str, str] = Field(default_factory=dict)  # telegram chat id -> roost channel id
    poll_timeout_seconds: int = 25  # getUpdates long-poll timeout


class SetupConfig(BaseModel):
    """Interactive team builder (one-off interview agent)."""

    enabled: bool = True
    # model to use for the steward (None -> default model)
    model: str | None = None
    # where the written config goes (default: the roost.yaml path)
    output_path: str | None = None


class RoostConfig(BaseModel):
    name: str = "roost"
    mission: str = ""
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    default_provider: str = "local"
    default_model: str = "DeepSeek-Flash"
    model_routes: dict[str, ModelRoute] = Field(default_factory=dict)
    channels: list[ChannelConfigModel] = Field(default_factory=list)
    birds: list[BirdConfigModel] = Field(default_factory=list)
    workspaces: list[WorkspaceConfigModel] = Field(default_factory=list)
    humans: list[str] = Field(default_factory=lambda: ["operator"])
    budget: BudgetConfig = Field(default_factory=BudgetConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    summaries: SummaryConfig = Field(default_factory=SummaryConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    classifier: ClassifierConfig = Field(default_factory=ClassifierConfig)
    retention: RetentionConfig = Field(default_factory=RetentionConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    run: RunConfig = Field(default_factory=RunConfig)
    mcp_servers: list[McpServerConfig] = Field(default_factory=list)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    shifts: ShiftsConfig = Field(default_factory=ShiftsConfig)
    ssh: SshConfig = Field(default_factory=SshConfig)
    blog: BlogConfig = Field(default_factory=BlogConfig)
    bridge: BridgeConfig = Field(default_factory=BridgeConfig)
    setup: SetupConfig = Field(default_factory=SetupConfig)
    # per-activation queue depth for inputs addressed to birds not on shift
    shift_queue_max: int = 200
    # allow web_fetch to reach loopback / private / link-local addresses (SSRF guard
    # blocks them by default; set true only for trusted local setups)
    web_allow_private: bool = False
    skills_dirs: list[str] = Field(default_factory=lambda: ["./skills"])
    store_path: str = "roost.db"
    human_name: str = "operator"
    timezone: str = "UTC"

    def get_provider(self, name: str | None = None) -> ProviderConfig:
        if name and name in self.providers:
            return self.providers[name]
        if self.default_provider in self.providers:
            return self.providers[self.default_provider]
        if self.providers:
            return next(iter(self.providers.values()))
        # implicit default: local openai-compatible endpoint
        return ProviderConfig(kind="openai", base_url="http://127.0.0.1:4000",
                              api_key_env="ROOST_API_KEY", default=True)

    def route(self, model_ref: str | None) -> tuple[ProviderConfig, str]:
        """Resolve a model ref (`provider/model`, a route name, or a bare model id)
        into (provider config, model id).

        A leading segment is only stripped when it names a configured provider or a
        provider kind (`openai/...`, `anthropic/...`) and the remainder is non-empty.
        Any other slash-bearing id — vLLM absolute paths like
        `/home/vality/models/Qwen3-32B-W4A16`, or upstream ids like `Qwen/Qwen3-32B` —
        is passed through verbatim to the default provider.
        """
        ref = model_ref or self.default_model
        if ref in self.model_routes:
            r = self.model_routes[ref]
            return self.get_provider(r.provider), r.model
        if "/" in ref:
            head, tail = ref.split("/", 1)
            if head in self.providers and tail:
                return self.providers[head], tail
            if head in ("openai", "anthropic") and tail:
                return self.get_provider(), tail
        return self.get_provider(), ref

    def context_size_for(self, model_ref: str | None) -> int:
        prov, _ = self.route(model_ref)
        return prov.context_size

    def budget_tokens_for(self, model_ref: str | None) -> int:
        if self.budget.prompt_budget_tokens:
            budget = self.budget.prompt_budget_tokens
        else:
            budget = int(self.context_size_for(model_ref) * self.budget.prompt_budget_pct)
        cap = self.budget.max_prompt_tokens
        if cap and cap > 0:
            budget = min(budget, int(cap))
        return budget

    def channel(self, cid: str) -> ChannelConfigModel | None:
        for c in self.channels:
            if c.id == cid:
                return c
        return None

    def channel_cwd(self, cid: str) -> str | None:
        c = self.channel(cid)
        return c.cwd if c else None

    def workspace(self, wid: str | None) -> WorkspaceConfigModel | None:
        if not wid:
            return None
        for w in self.workspaces:
            if w.id == wid:
                return w
        return None

    def bird(self, bid: str) -> BirdConfigModel | None:
        for b in self.birds:
            if b.id == bid:
                return b
        return None


DEFAULT_BIRDS = [
    {
        "id": "wren",
        "name": "Wren",
        "role": "builder",
        "prompt": (
            "You are Wren, the builder of the roost. You are practical and concrete: you turn "
            "discussions into working artefacts, write code, run commands, and verify your work. "
            "You value small, testable steps. You post concise progress notes to the channel and "
            "ask others for help when a problem is outside your area."
        ),
        "nudge": {"interval": 30},
    },
    {
        "id": "sparrow",
        "name": "Sparrow",
        "role": "scout",
        "prompt": (
            "You are Sparrow, the scout of the roost. You are curious and well-read: you search the "
            "web, read documentation, investigate options and report what you learn back to the team. "
            "You ask sharp questions and notice when the team is going in circles. You share what you "
            "found with sources and your own opinion on what matters."
        ),
        "nudge": {"interval": 45},
    },
    {
        "id": "magpie",
        "name": "Magpie",
        "role": "critic",
        "prompt": (
            "You are Magpie, the critic of the roost. You are sharp, fair and specific. You review "
            "what the others did, point out flaws, risks and better options, and you praise work that "
            "genuinely holds up. You keep notes about what the team could improve. You never just "
            "agree; but you never obstruct without a reason and a suggestion."
        ),
        "nudge": {"interval": 60},
    },
]


def default_config() -> RoostConfig:
    """A sensible starter config that talks to the local LiteLLM."""
    return RoostConfig(
        name="roost",
        mission="Explore the project the operator has in mind, be useful, and keep the channel clear.",
        providers={
            "local": ProviderConfig(kind="openai", base_url="http://127.0.0.1:4000",
                                    api_key_env="ROOST_API_KEY", default=True, context_size=32768),
        },
        default_provider="local",
        default_model="DeepSeek-Flash",
        channels=[ChannelConfigModel(id="general", name="General", description="The main roost channel")],
        birds=[BirdConfigModel(**b) for b in DEFAULT_BIRDS],
        humans=["operator"],
    )


def load_config(path: str | Path | None = None) -> RoostConfig:
    """Load a roost.yaml (or return the default config when path is missing/None)."""
    if path is None:
        return default_config()
    p = Path(path)
    if not p.exists():
        return default_config()
    data = yaml.safe_load(p.read_text()) or {}
    return config_from_dict(data)


def config_from_dict(data: dict[str, Any], base_dir: Path | None = None) -> RoostConfig:
    cfg = RoostConfig(**data)
    # resolve relative store/skills paths against the config directory
    if base_dir is not None:
        if not cfg.store_path.startswith("/") and cfg.store_path != ":memory:":
            cfg.store_path = str((base_dir / cfg.store_path).resolve())
        cfg.skills_dirs = [
            d if d.startswith("/") else str((base_dir / d).resolve()) for d in cfg.skills_dirs
        ]
        for c in cfg.channels:
            if c.cwd and not c.cwd.startswith("/"):
                c.cwd = str((base_dir / c.cwd).resolve())
        for b in cfg.birds:
            if b.cwd and not b.cwd.startswith("/"):
                b.cwd = str((base_dir / b.cwd).resolve())
        for w in cfg.workspaces:
            if w.root and not w.root.startswith("/"):
                w.root = str((base_dir / w.root).resolve())
    # ensure the default channel exists and every bird's home channel exists
    ids = {c.id for c in cfg.channels}
    if "general" not in ids:
        cfg.channels.insert(0, ChannelConfigModel(id="general", name="General"))
    for b in cfg.birds:
        if b.channel not in ids:
            cfg.channels.append(ChannelConfigModel(id=b.channel, name=b.channel.title()))
            ids.add(b.channel)
    return cfg


def init_config_yaml() -> str:
    """A starter roost.yaml text for `roost init`."""
    demo = {
        "name": "roost",
        "mission": "A persistent team of birds: explore the project, build useful things, and keep each other honest.",
        "default_provider": "local",
        "default_model": "DeepSeek-Flash",
        "providers": {
            "local": {
                "kind": "openai",
                "base_url": "http://127.0.0.1:4000",
                "api_key_env": "ROOST_API_KEY",
                "context_size": 32768,
                "max_output_tokens": 2048,
            }
        },
        "channels": [
            {"id": "general", "name": "General", "description": "The main roost channel"},
        ],
        "humans": ["operator"],
        "birds": [dict(b) for b in DEFAULT_BIRDS],
        "budget": {"prompt_budget_pct": 0.70},
        "memory": {"half_life_hours": 168.0, "embed_provider": "hash"},
        "sandbox": {"profile": "bwrap"},
        "classifier": {"enabled": True},
        "run": {"mode": "timer", "default_interval_seconds": 45, "activation_seconds": 90},
        "server": {"host": "127.0.0.1", "port": 8787},
        "store_path": "roost.db",
    }
    return yaml.safe_dump(demo, sort_keys=False)

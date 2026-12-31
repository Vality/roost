"""Tool registry and built-in tools for Roost birds.

A tool is an async callable `(ctx, **args) -> ToolResult` with a name, description and
JSON schema. `ToolContext` carries everything a tool may need (store, config, the bird,
the roost facade callbacks) so tools stay testable in isolation.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import RoostConfig
from .models import BackgroundTask, Message, Note, ToolResult, ToolSpec, parse_ts, utcnow
from .store import Store

log = logging.getLogger("roost.tools")


@dataclass
class ToolContext:
    """Everything a tool needs. `roost` is the facade (may be None in unit tests);"""

    store: Store
    cfg: RoostConfig
    bird_id: str
    channel: str = "general"
    roost: Any = None  # the Roost facade (post_message, trigger_bird, ...)
    extra: dict[str, Any] = field(default_factory=dict)
    # the task this activation is working on (when known): its project may name a workspace
    task_id: int | None = None

    # convenience accessors -----------------------------------------------------------
    @property
    def bird(self):
        return self.cfg.bird(self.bird_id)

    def project_workspace(self):
        """The workspace named by the project of the task this activation works on.

        A task belongs to a project (`tasks.project`); a project may name a workspace
        (`projects.workspace`, #188). That workspace is the project's home dir + tool
        scope for the duration of the activation. A project with no workspace but a
        legacy `root` gets an ad-hoc workspace rooted there (root-only, no overrides).
        """
        if self.task_id is None or self.store is None:
            return None
        try:
            task = self.store.get_task(int(self.task_id))
        except Exception:
            return None
        if task is None or not getattr(task, "project", None):
            return None
        proj = self.store.get_project(task.project)
        if proj is None:
            return None
        if getattr(proj, "workspace", None):
            ws = self.cfg.workspace(proj.workspace)
            if ws is not None:
                return ws
        if getattr(proj, "root", None):
            from .config import WorkspaceConfigModel
            return WorkspaceConfigModel(id=f"project-{proj.id}", root=proj.root)
        return None

    def project_room(self) -> str | None:
        """The room (channel id) of the project of the task this activation works on.

        A task belongs to a project (`tasks.project`); a project may name a room
        (`projects.room`, #188 slice 3) — the channel where its work is discussed.
        None when no task is known, or the project names no (known) channel.
        """
        if self.task_id is None or self.store is None:
            return None
        try:
            task = self.store.get_task(int(self.task_id))
        except Exception:
            return None
        if task is None or not getattr(task, "project", None):
            return None
        proj = self.store.get_project(task.project)
        if proj is None or not getattr(proj, "room", None):
            return None
        return proj.room if self.cfg.channel(proj.room) is not None else None

    def room(self) -> str:
        """The channel this activation talks in: the task's project room, else the bird's
        home channel (ctx.channel, as passed in by the runner)."""
        return self.project_room() or self.channel

    def workspace(self):
        """The workspace this bird acts in.

        Precedence: the task's project workspace (#188) > bird.workspace >
        channel.workspace > None. The project wins because a bird may be working a task
        in another project's room while its own config names a different workspace.
        """
        ws = self.project_workspace()
        if ws is not None:
            return ws
        b = self.bird
        if b is not None and getattr(b, "workspace", None):
            return self.cfg.workspace(b.workspace)
        ch = self.cfg.channel(self.channel)
        if ch is not None and getattr(ch, "workspace", None):
            return self.cfg.workspace(ch.workspace)
        return None

    def permission(self, key: str, default: Any = False) -> Any:
        """A bird permission with the active workspace's override applied."""
        b = self.bird
        base = (b.permissions or {}).get(key, default) if b is not None else default
        ws = self.workspace()
        if ws is not None and key in (ws.permissions or {}):
            return ws.permissions[key]
        return base

    def cwd(self) -> str | None:
        """The working directory for shell/file tools: an explicit bird cwd, else the
        bird's workspace root, else the channel cwd, else the sandbox root."""
        b = self.bird
        if b and b.cwd:
            return b.cwd
        ws = self.workspace()
        if ws is not None and ws.root:
            return ws.root
        ch = self.cfg.channel_cwd(self.channel)
        if ch:
            return ch
        sb = self.sandbox()
        return sb.cfg.workdir_root if sb is not None else None

    def sandbox(self):
        """The sandbox runner, with the active workspace's profile override applied."""
        sb = self.extra.get("sandbox")
        if sb is None:
            return None
        ws = self.workspace()
        if ws is not None and ws.sandbox_profile and ws.sandbox_profile != sb.cfg.profile:
            from .sandbox import Sandbox
            sb = Sandbox(sb.cfg.model_copy(update={"profile": ws.sandbox_profile}))
        return sb

    def classifier(self):
        return self.extra.get("classifier")

    def web(self):
        return self.extra.get("web")

    def skills(self):
        return self.extra.get("skills")

    def mcp(self):
        return self.extra.get("mcp")

    def summaries(self):
        return self.extra.get("summaries")

    def memory(self):
        return self.extra.get("memory")

    def recent_context(self, n: int = 12, max_chars: int = 2000) -> str:
        rows = self.store.list_messages(channel=self.channel, limit=n)
        text = "\n".join(f"{m.author_name}: {m.text}" for m in rows)
        return text[-max_chars:]


ToolFn = Callable[[ToolContext, dict[str, Any]], Awaitable[ToolResult]]


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    fn: ToolFn
    # category used by config permissions/classifier (`read`, `write`, `shell`, `comm`, ...)
    category: str = "general"

    def spec(self) -> ToolSpec:
        return ToolSpec(name=self.name, description=self.description, parameters=self.parameters)


class ToolRegistry:
    """Holds tools; builds the tool specs; dispatches calls."""

    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def gated_names(self) -> list[str]:
        """Tool names that the configured classifier gate covers (names or categories)."""
        return list(self._tools)

    @staticmethod
    def is_gated(tool: Tool, gate_tools: list[str] | None) -> bool:
        """True when `gate_tools` (tool names or categories) covers this tool."""
        gates = set(gate_tools or [])
        return tool.name in gates or tool.category in gates

    @staticmethod
    def permission_allows(ctx: ToolContext, tool: Tool) -> bool:
        """Per-bird permission check by tool category (and legacy shell/write keys).

        A bird's `permissions` map may set a category (`read`, `write`, `shell`, `net`,
        `comm`, `skills`, `mcp`, `tasks`, `ssh`, `blog`, `shifts`) to false to disable
        that whole category, or the legacy `shell`/`write` keys. `read_outside_cwd` and
        `write_outside_cwd` are handled by the file tools themselves.
        """
        b = ctx.bird
        if b is None:
            return True
        # explicit category switch (a workspace's `permissions` may override the bird's)
        if ctx.permission(tool.category, True) is False:
            return False
        return True

    async def _gate(self, tool: Tool, args: dict[str, Any], ctx: ToolContext) -> ToolResult | None:
        """Run the classifier gate for `tool` when the config says it is gated.

        Returns a ToolResult (a denial) when blocked, else None (allowed / not gated).
        """
        cls = ctx.classifier()
        if cls is None:
            return None
        if not self.is_gated(tool, getattr(ctx.cfg.classifier, "gate_tools", None)):
            return None
        action, kind = _gate_action(tool, args)
        verdict = await cls.classify(action, kind, ctx.recent_context())
        if ctx.roost is not None:
            ctx.roost.record_classifier(ctx.bird_id, kind, action[:500], verdict)
        if not verdict.allowed:
            return ToolResult(ok=False,
                              error=f"blocked by the safety classifier ({verdict.verdict}): {verdict.reason}")
        return None

    def specs_for(self, bird_tools: list[str] | None, *, channel_tools: list[str] | None = None,
                  mcp_tools: list[ToolSpec] | None = None,
                  workspace_tools: list[str] | None = None) -> list[ToolSpec]:
        """The ToolSpecs a bird should see. `bird_tools` is its allowlist ('*' = all);
        `workspace_tools` (when set) restricts the set further."""
        allow = set(bird_tools or ["*"])
        ws_allow = set(workspace_tools) if workspace_tools is not None else None
        specs: list[ToolSpec] = []
        for name, t in self._tools.items():
            if ("*" in allow or name in allow) and (
                    ws_allow is None or "*" in ws_allow or name in ws_allow):
                specs.append(t.spec())
        for s in mcp_tools or []:
            specs.append(s)
        return specs

    async def execute(self, name: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        t = self._tools.get(name)
        if t is None:
            return ToolResult(ok=False, error=f"unknown tool {name!r}")
        # per-bird allowlist
        b = ctx.bird
        if b is not None and not b.allows(name):
            return ToolResult(ok=False, error=f"tool {name!r} is not enabled for {ctx.bird_id}")
        # per-workspace allowlist: a workspace may restrict the tool set further
        ws = ctx.workspace()
        if ws is not None and ws.tools is not None and "*" not in ws.tools and name not in ws.tools:
            return ToolResult(ok=False,
                              error=f"tool {name!r} is not enabled in workspace {ws.id!r}")
        # per-bird permission by category (and legacy shell/write keys)
        if not self.permission_allows(ctx, t):
            return ToolResult(ok=False,
                              error=f"tool {name!r} ({t.category}) is disabled for {ctx.bird_id} by its permissions")
        if not isinstance(args, dict):
            args = {}
        # recover a misnamed single argument before the gate so the classifier sees the
        # real command (e.g. `{"string": "rm -rf /"}` for `shell`, not `tool shell: {...}`)
        args = _coerce_args(t, args)
        # central classifier gate for every tool the config lists in classifier.gate_tools
        denied = await self._gate(t, args, ctx)
        if denied is not None:
            return denied
        try:
            return await t.fn(ctx, args)
        except Exception as exc:  # a tool must never crash the runner
            log.exception("tool %s raised", name)
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")


def _coerce_args(tool: Tool, args: dict[str, Any]) -> dict[str, Any]:
    """Recover a model's misnamed single argument.

    A local model sometimes emits the right value under a generic key instead of the
    argument name (`{"string": "cd /work && ls"}` for the `shell` tool's `command`,
    observed from DeepSeek-V4.1's DSML emitter). When a tool declares exactly one
    required property, that property is missing, no supplied key is a declared
    property, and exactly one supplied value is a non-empty string, use that value
    for the required property. Anything else is returned unchanged (the tool's own
    argument check reports the error).
    """
    if not args:
        return args
    req = tool.parameters.get("required") or []
    if len(req) != 1:
        return args
    need = req[0]
    if need in args:
        return args
    props = tool.parameters.get("properties") or {}
    if any(k in props for k in args):
        return args
    values = [v for v in args.values() if isinstance(v, str) and v.strip()]
    if len(values) != 1 or len(args) != 1:
        return args
    return {**args, need: values[0]}


# ======================================================================================
# built-in tools
# ======================================================================================


def _obj(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or []}


async def _tool_say(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    text = str(args.get("text", "")).strip()
    to = args.get("to") or args.get("to_bird")
    if not text and not to:
        return ToolResult(ok=False, error="say needs `text` (and optionally `to`)")
    targets: list[str] = []
    if isinstance(to, list):
        targets = [str(t).lstrip("@") for t in to]
    elif to:
        targets = [t.lstrip("@") for t in str(to).replace(",", " ").split() if t.strip()]
    mentions: list[str] = []
    # parse @mentions out of the text too
    import re
    for m in re.findall(r"@([A-Za-z0-9_\-]+)", text):
        if m not in mentions:
            mentions.append(m)
    for t in targets:
        if t not in mentions:
            mentions.append(t)
    # valid mention ids: birds by id or display name (case-insensitive), humans
    valid = set()
    for row in ctx.store.list_bird_rows():
        valid.add(row["id"])
        valid.add(row["name"].lower())
    valid |= {h.lower() for h in (ctx.cfg.humans or [])}
    resolved: list[str] = []
    name_to_id = {row["name"].lower(): row["id"] for row in ctx.store.list_bird_rows()}
    for m in mentions:
        ml = m.lower()
        if ml in name_to_id:
            resolved.append(name_to_id[ml])
        elif ml in valid:
            resolved.append(ml)
    # optional target branch: post to another channel (defaults to the bird's home channel)
    channel = str(args.get("channel") or ctx.channel)
    known_channels = {c.id for c in ctx.cfg.channels}
    if channel not in known_channels:
        return ToolResult(ok=False, error=f"unknown channel {channel!r}; channels: {', '.join(sorted(known_channels))}")
    # owner directive: the turn's think block travels with the message when the bird
    # has thinking enabled (collapsed in the UI, full text in the event log)
    say_meta = {"thinking": ctx.extra["thinking"]} if ctx.extra.get("thinking") else None
    if ctx.roost is not None:
        msg = await ctx.roost.post_bird_message(ctx.bird_id, channel, text, mentions=resolved,
                                                 trigger="say", meta=say_meta)
    else:
        msg = ctx.store.add_message(Message(channel=channel, author_type="bird",
                                            author_id=ctx.bird_id, author_name=ctx.bird_id.title(),
                                            text=text, mentions=resolved, trigger="say",
                                            meta=say_meta or {}))
    if msg is None:
        return ToolResult(ok=False,
                          error="the message was empty after cleaning (repetition/markup only) — "
                                "nothing was posted; write a short normal message and try again")
    triggered: list[str] = []
    if ctx.roost is not None:
        for mid in resolved:
            if any(r["id"] == mid for r in ctx.store.list_bird_rows()) and mid != ctx.bird_id:
                # fire the mentioned bird immediately but do not block this activation on it;
                # the anti-ping-pong guard may skip the trigger (the message stays in the feed)
                task = ctx.roost.spawn_trigger(mid, reason="mentioned", trigger_text=text,
                                               source_bird=ctx.bird_id)
                if task is not None:
                    triggered.append(mid)
    return ToolResult(ok=True, content=f"posted message #{msg.id}" +
                      (f"; triggered {', '.join(triggered)}" if triggered else ""),
                      data={"message_id": msg.id, "mentions": resolved, "triggered": triggered})


async def _tool_note(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    text = str(args.get("text", "")).strip()
    if not text:
        return ToolResult(ok=False, error="note needs `text`")
    tags = args.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    n = ctx.store.add_note(Note(bird_id=ctx.bird_id, text=text, tags=list(tags)))
    return ToolResult(ok=True, content=f"saved note #{n.id} to your notebook", data={"note_id": n.id})


async def _tool_notes_list(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    notes = ctx.store.list_notes(ctx.bird_id, limit=int(args.get("limit", 50)))
    if not notes:
        return ToolResult(ok=True, content="(your notebook is empty)")
    text = "\n".join(f"- [{n.ts[:16]}] {n.text}" + (f" (tags: {', '.join(n.tags)})" if n.tags else "")
                     for n in notes)
    return ToolResult(ok=True, content=text, data={"count": len(notes)})


async def _tool_remember(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    text = str(args.get("text", "")).strip()
    if not text:
        return ToolResult(ok=False, error="remember needs `text`")
    scope = str(args.get("scope", "group"))
    if scope not in ("group",) and not scope.startswith("bird:"):
        scope = "group"
    importance = args.get("importance")
    try:
        importance = float(importance) if importance is not None else None
    except (TypeError, ValueError):
        importance = None
    mm = ctx.memory()
    if mm is not None:
        m = mm.add(text, scope=scope, author_id=ctx.bird_id, importance=importance)
        mid = m.id
    else:
        from .models import Memory
        mid = ctx.store.add_memory(Memory(scope=scope, author_id=ctx.bird_id, text=text)).id
    return ToolResult(ok=True, content=f"remembered (#{mid}, scope={scope})", data={"memory_id": mid})


async def _tool_recall(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    query = str(args.get("query", "")).strip()
    mm = ctx.memory()
    if mm is None:
        return ToolResult(ok=False, error="memory is not available")
    scope = args.get("scope")
    if scope is not None:
        scope = str(scope)
    hits = mm.recall(query, scope=scope, limit=int(args.get("limit", 6)))
    if not hits:
        return ToolResult(ok=True, content="(no relevant memories)", data={"hits": []})
    lines = []
    out = []
    for m, score in hits:
        mm.touch(m)
        lines.append(f"- [{m.id}] (score {score:.2f}) {m.text}")
        out.append({"id": m.id, "text": m.text, "score": round(score, 3), "scope": m.scope})
    return ToolResult(ok=True, content="\n".join(lines), data={"hits": out})


async def _tool_summary(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    """Ask for a summary of a period (1h, 1d, 7d, 1w, 1mo, 1y) or a bucket name."""
    period = str(args.get("period", "1h")).strip().lower()
    from .summaries import parse_period
    now = datetime.now(UTC)
    sm = ctx.summaries()
    # direct bucket name
    bucket_alias = {"hour": "hour", "1h": "hour", "day": "day", "1d": "day", "week": "week",
                    "1w": "week", "7d": "week", "month": "month", "1mo": "month",
                    "year": "year", "1y": "year"}
    if period in bucket_alias and sm is not None:
        b = bucket_alias[period]
        s = sm.summary_for(b, ctx.channel) or sm.summary_for(b, None)
        if s and s.text.strip():
            return ToolResult(ok=True, content=f"[{b}] {s.text.strip()}", data={"bucket": b})
        # build on demand
        try:
            start, end = parse_period(period, now)
            end_dt = parse_ts(end)
            msgs = [m for m in ctx.store.list_messages(channel=ctx.channel, since_ts=start) if parse_ts(m.ts) <= end_dt]
            if msgs:
                from .summaries import extractive_summary
                return ToolResult(ok=True, content=f"[{period}] " + extractive_summary(msgs),
                                  data={"bucket": period, "on_demand": True})
        except Exception as exc:
            return ToolResult(ok=False, error=str(exc))
        return ToolResult(ok=True, content="(no messages in that period)", data={"bucket": b})
    # generic period: gather messages and extract
    try:
        start, end = parse_period(period, now)
    except Exception:
        return ToolResult(ok=False, error="unrecognised period")
    end_dt = parse_ts(end)
    msgs = [m for m in ctx.store.list_messages(channel=ctx.channel, since_ts=start) if parse_ts(m.ts) <= end_dt]
    if not msgs:
        return ToolResult(ok=True, content=f"(no messages in the last {period})", data={"count": 0})
    from .summaries import extractive_summary
    return ToolResult(ok=True, content=extractive_summary(msgs, max_chars=3000),
                      data={"count": len(msgs), "period": period})


async def _tool_search_log(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    query = str(args.get("query", "")).strip()
    if not query:
        return ToolResult(ok=False, error="search_log needs `query`")
    limit = int(args.get("limit", 10))
    channel = args.get("channel") or ctx.channel
    before = args.get("before")
    after = args.get("after")
    # optional extra period filter: `period` = "7d" etc -> after = now - period
    period = args.get("period")
    if period:
        from .summaries import parse_period
        after = parse_period(str(period))[0]
    hits = ctx.store.search_messages(query, channel=channel, limit=limit, before_ts=before,
                                     after_ts=after)
    if not hits:
        return ToolResult(ok=True, content="(no matching messages)", data={"hits": []})
    lines = []
    out = []
    for m in hits:
        lines.append(f"[{m.ts[:19]}] #{m.id} {m.author_name}: {m.text[:300]}")
        out.append({"id": m.id, "ts": m.ts, "author": m.author_name, "text": m.text[:500]})
    return ToolResult(ok=True, content="\n".join(lines), data={"hits": out})


async def _tool_feed_read(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    limit = int(args.get("limit", 20))
    channel = args.get("channel") or ctx.channel
    rows = ctx.store.list_messages(channel=channel, limit=limit)
    if not rows:
        return ToolResult(ok=True, content="(no messages)", data={"messages": []})
    lines = [f"[{m.ts[:19]}] {m.author_name}: {m.text[:400]}" for m in rows]
    return ToolResult(ok=True, content="\n".join(lines), data={"count": len(rows)})


async def _tool_web_search(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    query = str(args.get("query", "")).strip()
    if not query:
        return ToolResult(ok=False, error="web_search needs `query`")
    web = ctx.web()
    if web is None:
        return ToolResult(ok=False, error="web access is not configured")
    try:
        results = await web.search(query, count=int(args.get("count", 5)))
    except Exception as exc:
        return ToolResult(ok=False, error=f"search failed: {exc}")
    if not results:
        return ToolResult(ok=True, content="(no results)", data={"results": []})
    lines = [f"{i + 1}. {r.title}\n   {r.url}\n   {r.snippet}" for i, r in enumerate(results)]
    return ToolResult(ok=True, content="\n".join(lines),
                      data={"results": [r.to_dict() for r in results]})


async def _tool_web_fetch(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    url = str(args.get("url", "")).strip()
    if not url:
        return ToolResult(ok=False, error="web_fetch needs `url`")
    web = ctx.web()
    if web is None:
        return ToolResult(ok=False, error="web access is not configured")
    try:
        text = await web.fetch(url, max_chars=int(args.get("max_chars", 8000)))
    except Exception as exc:
        return ToolResult(ok=False, error=f"fetch failed: {exc}")
    return ToolResult(ok=True, content=text or "(empty page)", data={"url": url})


#: a shell command that is not a command at all: leaked tool-call markup (a closing
#: tag, DSML token), or the JSON argument object emitted as the command string
#: (observed from DeepSeek-V4.1: `ls /</ ;</`, `{"command": "ls /work`,
#: `ls /work/work</work>ls -la /work`). Such a command is a malformed emission; it
#: is refused with the same "needs `command`" shape so the runner's malformed-args
#: guard counts it instead of running shell noise.
_GARBLED_SHELL_RE = re.compile(
    r"｜\s*DSML\s*｜|<｜|</|^\s*\{\s*\"(?:command|text|path|content)\"",
    re.IGNORECASE)


def _garbled_shell_command(cmd: str) -> bool:
    return bool(_GARBLED_SHELL_RE.search(cmd))


async def _tool_shell(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    cmd = str(args.get("command", "")).strip()
    if not cmd:
        return ToolResult(ok=False, error="shell needs `command`")
    if _garbled_shell_command(cmd):
        return ToolResult(ok=False, error=(
            "shell needs `command` — the command text contains leaked markup or a JSON "
            "wrapper (e.g. `</shell>`, `<｜DSML｜`, `{\"command\": …`); send the plain "
            "shell command as a single string"))
    sb = ctx.sandbox()
    if sb is None:
        return ToolResult(ok=False, error="sandbox is not configured")
    b = ctx.bird
    if b is not None and not ctx.permission("shell", True):
        return ToolResult(ok=False, error="shell is disabled for this bird by its permissions")
    # (the classifier gate is applied centrally in ToolRegistry.execute via gate_tools)
    bird_user = getattr(b, "os_user", None) if b is not None else None
    ws = ctx.workspace()
    ws_env = dict(ws.env) if (ws is not None and ws.env) else None
    res = await sb.run(cmd, cwd=args.get("cwd") or ctx.cwd(), timeout=args.get("timeout"),
                       os_user=bird_user, extra_env=ws_env)
    content = ""
    if res.stdout:
        content += res.stdout
    if res.stderr:
        content += ("\n--stderr--\n" + res.stderr) if content else res.stderr
    content = content.strip() or f"(exit {res.exit_code})"
    return ToolResult(ok=res.ok, content=content,
                      error=res.error if not res.ok else None,
                      data={"exit_code": res.exit_code, "profile": res.profile})


#: the sandbox bind-mounts the working directory at `/work` for the shell tool, so a
#: bird that learned `/work/...` from shell often passes that path to the file tools
#: too (observed 31 Dec: heron's 9 KB write_file to `/work/src/roost/mcp_server.py`
#: failed with "outside the working directory"). Treat a leading `/work` as cwd.
_WORK_PREFIX = "/work"


def _file_tool_path(cwd: str, path_s: str) -> Path:
    """Resolve a file-tool path, accepting the sandbox name `/work` for cwd."""
    s = str(path_s or "").strip()
    if s == _WORK_PREFIX:
        s = "."
    elif s.startswith(_WORK_PREFIX + "/"):
        s = s[len(_WORK_PREFIX) + 1:]
    p = Path(s)
    if not p.is_absolute():
        p = Path(cwd) / p
    return p


async def _tool_write_file(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    path_s = str(args.get("path", "")).strip()
    content = args.get("content", "")
    if not path_s:
        return ToolResult(ok=False, error="write_file needs `path`")
    b = ctx.bird
    if b is not None and not ctx.permission("write", True):
        return ToolResult(ok=False, error="writing files is disabled for this bird by its permissions")
    cwd = ctx.cwd() or "."
    p = _file_tool_path(cwd, path_s)
    # confined to cwd unless the bird is explicitly allowed
    allow_outside = bool(ctx.permission("write_outside_cwd", False))
    try:
        resolved = p.resolve()
        base = Path(cwd).resolve()
        if not allow_outside and base not in resolved.parents and resolved != base:
            return ToolResult(ok=False, error=f"path {resolved} is outside the working directory")
    except OSError as exc:
        return ToolResult(ok=False, error=str(exc))
    # (the classifier gate is applied centrally in ToolRegistry.execute via gate_tools)
    try:
        resolved.parent.mkdir(parents=True, exist_ok=True)
        resolved.write_text(str(content), encoding="utf-8")
    except OSError as exc:
        return ToolResult(ok=False, error=f"cannot write: {exc}")
    return ToolResult(ok=True, content=f"wrote {len(str(content))} bytes to {resolved}",
                      data={"path": str(resolved)})


async def _tool_edit_file(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    """Replace an exact `old` snippet with `new` (targeted edit; tool audit 2026-12-31).

    Birds have no patch tool, so edits used to be whole-file rewrites or long shell
    `python3 -c` / heredoc scripts (which produced the malformed-tool-args failures).
    """
    path_s = str(args.get("path", "")).strip()
    old = args.get("old")
    new = args.get("new")
    if not path_s:
        return ToolResult(ok=False, error="edit_file needs `path`")
    if not isinstance(old, str):
        return ToolResult(ok=False, error="edit_file needs `old` (the exact text to replace)")
    if not isinstance(new, str):
        return ToolResult(ok=False, error="edit_file needs `new` (the replacement text)")
    if not old:
        return ToolResult(ok=False, error="edit_file `old` must not be empty")
    b = ctx.bird
    if b is not None and not ctx.permission("write", True):
        return ToolResult(ok=False, error="writing files is disabled for this bird by its permissions")
    cwd = ctx.cwd() or "."
    p = _file_tool_path(cwd, path_s)
    allow_outside = bool(ctx.permission("write_outside_cwd", False))
    try:
        resolved = p.resolve()
        base = Path(cwd).resolve()
        if not allow_outside and base not in resolved.parents and resolved != base:
            return ToolResult(ok=False, error=f"path {resolved} is outside the working directory")
    except OSError as exc:
        return ToolResult(ok=False, error=str(exc))
    try:
        text = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        return ToolResult(ok=False, error=f"cannot read: {exc}")
    n = text.count(old)
    if n == 0:
        return ToolResult(ok=False, error=f"edit_file: `old` text not found in {resolved}")
    replace_all = bool(args.get("replace_all", False))
    if n > 1 and not replace_all:
        return ToolResult(ok=False, error=(
            f"edit_file: `old` occurs {n} times in {resolved}; include more context or set "
            "replace_all=true"))
    out = text.replace(old, new) if replace_all else text.replace(old, new, 1)
    try:
        resolved.write_text(out, encoding="utf-8")
    except OSError as exc:
        return ToolResult(ok=False, error=f"cannot write: {exc}")
    return ToolResult(ok=True, content=f"edited {resolved} ({n if replace_all else 1} replacement(s))",
                      data={"path": str(resolved)})


async def _tool_read_file(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    path_s = str(args.get("path", "")).strip()
    if not path_s:
        return ToolResult(ok=False, error="read_file needs `path`")
    cwd = ctx.cwd() or "."
    p = _file_tool_path(cwd, path_s)
    # L6: confine reads to the working directory unless explicitly permitted
    allow_outside = bool(ctx.permission("read_outside_cwd", False))
    try:
        resolved = p.resolve()
        base = Path(cwd).resolve()
        if not allow_outside and base not in resolved.parents and resolved != base:
            return ToolResult(ok=False, error=f"path {resolved} is outside the working directory")
    except OSError as exc:
        return ToolResult(ok=False, error=str(exc))
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return ToolResult(ok=False, error=f"cannot read: {exc}")
    max_chars = int(args.get("max_chars", 8000))
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n...[truncated {len(text) - max_chars} chars]"
    return ToolResult(ok=True, content=text, data={"path": str(p)})


async def _tool_list_dir(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    cwd = ctx.cwd() or "."
    p = _file_tool_path(cwd, args.get("path") or ".")
    allow_outside = bool(ctx.permission("read_outside_cwd", False))
    try:
        resolved = p.resolve()
        base = Path(cwd).resolve()
        if not allow_outside and base not in resolved.parents and resolved != base:
            return ToolResult(ok=False, error=f"path {resolved} is outside the working directory")
    except OSError as exc:
        return ToolResult(ok=False, error=str(exc))
    try:
        entries = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name))
    except OSError as exc:
        return ToolResult(ok=False, error=f"cannot list: {exc}")
    lines = [f"{e.name}/" if e.is_dir() else e.name for e in entries[:200]]
    return ToolResult(ok=True, content="\n".join(lines) or "(empty)", data={"path": str(p)})


async def _tool_skills_list(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    sm = ctx.skills()
    if sm is None:
        return ToolResult(ok=True, content="(no skills available)")
    b = ctx.bird
    names = b.skills if b else []
    if args.get("rescan"):
        sm.scan()
    skills = sm.list(names)
    if not skills:
        return ToolResult(ok=True, content="(no skills available to you)")
    lines = [f"- {s.name}: {s.description}" for s in skills]
    return ToolResult(ok=True, content="\n".join(lines),
                      data={"skills": [{"name": s.name, "description": s.description,
                                        "tags": list(s.tags)} for s in skills]})


async def _tool_skill_load(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    name = str(args.get("name", "")).strip()
    if not name:
        return ToolResult(ok=False, error="skill_load needs `name`")
    sm = ctx.skills()
    if sm is None:
        return ToolResult(ok=False, error="no skills manager")
    b = ctx.bird
    sk = sm.load(name, names_allowed=(b.skills if b else None))
    if sk is None and args.get("rescan"):
        sm.scan()
        sk = sm.load(name, names_allowed=(b.skills if b else None))
    if sk is None:
        return ToolResult(ok=False, error=f"no skill named {name!r} available to you")
    return ToolResult(ok=True, content=sk.body, data={"name": sk.name})


def _mcp_allowed(ctx: ToolContext, server: str) -> bool:
    """Enforce a bird's `mcp` allowlist (None/empty or '*' means all configured servers)."""
    b = ctx.bird
    allow = getattr(b, "mcp", None) if b is not None else None
    if not allow or "*" in allow:
        return True
    return server in allow


def _mcp_names(ctx: ToolContext) -> list[str]:
    mm = ctx.mcp()
    if mm is None:
        return []
    return [n for n, st in mm.servers.items() if st.cfg.enabled and _mcp_allowed(ctx, n)]


async def _tool_mcp_list_tools(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    mm = ctx.mcp()
    if mm is None:
        return ToolResult(ok=False, error="no MCP manager")
    server = str(args.get("server", "")).strip()
    if not server:
        names = _mcp_names(ctx)
        return ToolResult(ok=True, content="MCP servers: " + ", ".join(names), data={"servers": names})
    if not _mcp_allowed(ctx, server):
        return ToolResult(ok=False, error=f"MCP server {server!r} is not enabled for {ctx.bird_id}")
    refresh = bool(args.get("refresh"))
    try:
        tools = await mm.list_tools(server, refresh=refresh)
    except Exception as exc:
        return ToolResult(ok=False, error=f"mcp list failed: {exc}")
    lines = [f"- {t.name}: {t.summary()}" for t in tools]
    return ToolResult(ok=True, content="\n".join(lines) or "(no tools)",
                      data={"tools": [{"name": t.name, "summary": t.summary()} for t in tools]})


async def _tool_mcp_describe(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    mm = ctx.mcp()
    if mm is None:
        return ToolResult(ok=False, error="no MCP manager")
    server = str(args.get("server", "")).strip()
    tool = str(args.get("tool", "")).strip()
    if not _mcp_allowed(ctx, server):
        return ToolResult(ok=False, error=f"MCP server {server!r} is not enabled for {ctx.bird_id}")
    try:
        t = await mm.describe_tool(server, tool)
    except Exception as exc:
        return ToolResult(ok=False, error=f"mcp describe failed: {exc}")
    content = f"{t.name}: {t.description}\n\nInput schema:\n{json.dumps(t.input_schema, indent=1)}"
    return ToolResult(ok=True, content=content, data={"schema": t.input_schema})


async def _tool_mcp_call(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    mm = ctx.mcp()
    if mm is None:
        return ToolResult(ok=False, error="no MCP manager")
    server = str(args.get("server", "")).strip()
    tool = str(args.get("tool", "")).strip()
    if not _mcp_allowed(ctx, server):
        return ToolResult(ok=False, error=f"MCP server {server!r} is not enabled for {ctx.bird_id}")
    arguments = args.get("arguments") or {}
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            return ToolResult(ok=False, error="arguments must be a JSON object")
    try:
        res = await mm.call(server, tool, arguments)
    except Exception as exc:
        return ToolResult(ok=False, error=f"mcp call failed: {exc}")
    return ToolResult(ok=bool(res.get("ok")), content=res.get("content", ""),
                      data={"blocks": res.get("blocks", [])})


async def _tool_bgtask_start(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    cmd = str(args.get("command", "")).strip()
    if not cmd:
        return ToolResult(ok=False, error="bgtask_start needs `command`")
    b = ctx.bird
    if b is not None and not ctx.permission("shell", True):
        return ToolResult(ok=False, error="shell is disabled for this bird")
    # (the classifier gate is applied centrally in ToolRegistry.execute via gate_tools)
    sb = ctx.sandbox()
    store = ctx.store

    async def on_exit(rc: int, tail: str) -> None:
        rows = [t for t in store.list_bgtasks() if t.pid == pid]
        for row in rows:
            store.update_bgtask(row.id, status="done" if rc == 0 else "failed",
                                output_tail=tail or None, finished_at=utcnow())

    row = store.add_bgtask(BackgroundTask(bird_id=ctx.bird_id, channel=ctx.channel, command=cmd,
                                          pid=None, status="running"))
    bird_user = getattr(b, "os_user", None) if b is not None else None
    ws = ctx.workspace()
    ws_env = dict(ws.env) if (ws is not None and ws.env) else None
    pid = await sb.start_background(cmd, cwd=args.get("cwd") or ctx.cwd(),
                                    on_exit=on_exit, os_user=bird_user,
                                    extra_env=ws_env) if sb else None
    store.update_bgtask(row.id, pid=pid)
    return ToolResult(ok=True, content=f"started background task #{row.id} (pid {pid})",
                      data={"task_id": row.id, "pid": pid})


async def _tool_bgtask_list(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    tasks = ctx.store.list_bgtasks(bird_id=ctx.bird_id)
    if not tasks:
        return ToolResult(ok=True, content="(no background tasks)")
    lines = []
    for t in tasks[-20:]:
        tail = f" — {t.output_tail[-400:]}" if t.output_tail else ""
        lines.append(f"- #{t.id} [{t.status}] (pid {t.pid}) {t.command}{tail}")
    return ToolResult(ok=True, content="\n".join(lines),
                      data={"count": len(tasks),
                            "tasks": [{"id": t.id, "status": t.status, "command": t.command,
                                       "output_tail": t.output_tail} for t in tasks[-20:]]})


async def _tool_yield(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    reason = str(args.get("reason", "")).strip()
    if not reason:
        # The reason is required so a bird that worked and then stopped still tells the
        # room what it did. The activation still ends (data.yield) so the bird is not
        # trapped in a loop; the runner falls back to the bird's last text if any.
        return ToolResult(ok=False,
                          error="yield needs a one-line `reason` (what you did or found this turn)",
                          data={"yield": True, "reason": ""})
    return ToolResult(ok=True, content=f"yielded: {reason}",
                      data={"yield": True, "reason": reason})


async def _tool_done(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    """Record what the bird is doing next (its intent) and stop this activation."""
    intent = str(args.get("intent", "") or args.get("text", "")).strip()
    if intent:
        ctx.store.update_bird_state(ctx.bird_id, intent=intent[:300])
    return ToolResult(ok=True, content="noted", data={"yield": True, "intent": intent})


# --- task board tools -----------------------------------------------------------------


def _task_line(task) -> str:
    who = f" @{task.assignee}" if task.assignee else ""
    proj = f" [{getattr(task, 'project', 'general')}]"
    desc = f" — {task.description}" if task.description else ""
    return f"#{task.id} {proj}[{task.status}|p{task.priority}] {task.title}{who}{desc}"


async def _tool_task_list(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    label = args.get("label")
    project = args.get("project")
    if ctx.roost is not None:
        tasks = ctx.roost.list_tasks(status=args.get("status"), channel=args.get("channel"),
                                     assignee=args.get("assignee"), label=label, project=project)
    else:
        tasks = ctx.store.list_tasks(status=args.get("status"), channel=args.get("channel"),
                                     assignee=args.get("assignee"), label=label, project=project)
    if not tasks:
        return ToolResult(ok=True, content="(no tasks on the board)", data={"tasks": []})
    lines = [_task_line(x) for x in tasks]
    # include notes on detail request or when the caller asks for one task via task_show
    return ToolResult(ok=True, content="\n".join(lines),
                      data={"tasks": [{"id": x.id, "title": x.title, "status": x.status,
                                       "priority": x.priority, "assignee": x.assignee,
                                       "description": x.description, "due_at": x.due_at,
                                       "labels": list(x.labels or []), "project": x.project,
                                       "notes": [n["text"] for n in x.notes]} for x in tasks]})


async def _tool_task_show(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    tid = _as_int(args.get("id") or args.get("task_id"))
    if tid is None:
        return ToolResult(ok=False, error="task_show needs `id`")
    task = ctx.store.get_task(tid)
    if task is None:
        return ToolResult(ok=False, error=f"no task #{tid}")
    lines = [_task_line(task), f"created by {task.created_by} at {task.created_at}; updated {task.updated_at}"]
    if task.done_at:
        lines.append(f"done at {task.done_at}")
    if task.description:
        lines.append("description: " + task.description)
    if task.notes:
        lines.append("notes:")
        for n in task.notes:
            lines.append(f"  - [{n['ts'][:16]}] {n['author_name'] or n['author_id']}: {n['text']}")
    return ToolResult(ok=True, content="\n".join(lines),
                      data={"task": {"id": task.id, "title": task.title, "status": task.status,
                                     "priority": task.priority, "assignee": task.assignee,
                                     "project": task.project,
                                     "description": task.description, "notes": task.notes}})


async def _tool_task_add(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    title = str(args.get("title", "")).strip()
    if not title:
        return ToolResult(ok=False, error="task_add needs `title`")
    b = ctx.bird
    name = b.display_name() if b is not None else ctx.bird_id
    desc = str(args.get("description", ""))
    priority = _as_int(args.get("priority")) or 2
    assignee = args.get("assignee")
    channel = str(args.get("channel") or ctx.channel)
    due_at = args.get("due_at")
    labels = args.get("labels")
    project = args.get("project")
    if ctx.roost is not None:
        try:
            task = await ctx.roost.add_task(title, description=desc, channel=channel, priority=priority,
                                            assignee=(str(assignee) if assignee else None),
                                            author_id=ctx.bird_id, author_name=name,
                                            due_at=due_at, labels=labels, project=project)
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
    else:
        from .models import Task
        if assignee and ctx.store.get_bird_row(str(assignee)) is None:
            assignee = None
        task = ctx.store.add_task(Task(title=title[:200], description=desc, channel=channel,
                                       priority=min(3, max(1, priority)),
                                       assignee=(str(assignee) if assignee else None),
                                       created_by=ctx.bird_id,
                                       due_at=(str(due_at) if due_at else None),
                                       labels=list(labels or []) if not isinstance(labels, str)
                                       else [x for x in labels.replace(",", " ").split() if x]))
    return ToolResult(ok=True, content=f"added task #{task.id}: {_task_line(task)}",
                      data={"task_id": task.id})


async def _tool_task_update(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    tid = _as_int(args.get("id") or args.get("task_id"))
    if tid is None:
        return ToolResult(ok=False, error="task_update needs `id`")
    fields: dict[str, Any] = {}
    for k in ("title", "description", "status", "priority", "assignee", "due_at", "labels", "project"):
        if k in args and args[k] is not None:
            fields[k] = args[k]
    if "status" in fields:
        st = str(fields["status"]).strip().lower()
        from .models import TASK_STATUSES
        if st not in TASK_STATUSES:
            return ToolResult(ok=False, error=f"unknown status {st!r}; valid: {', '.join(TASK_STATUSES)}")
        fields["status"] = st
    if not fields:
        return ToolResult(ok=False, error="task_update needs at least one of: title, description, "
                                          "status, priority, assignee, due_at, labels, project")
    if ctx.roost is not None:
        try:
            task = await ctx.roost.update_task(tid, author_id=ctx.bird_id, **fields)
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
    else:
        task = ctx.store.update_task(tid, **fields)
        if task is not None and fields.get("status") == "done":
            task = ctx.store.update_task(tid, done_at=utcnow())
    if task is None:
        return ToolResult(ok=False, error=f"no task #{tid}")
    return ToolResult(ok=True, content=f"updated task: {_task_line(task)}", data={"task_id": tid})


async def _tool_task_note(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    tid = _as_int(args.get("id") or args.get("task_id"))
    text = str(args.get("text", "")).strip()
    if tid is None or not text:
        return ToolResult(ok=False, error="task_note needs `id` and `text`")
    b = ctx.bird
    name = b.display_name() if b is not None else ctx.bird_id
    if ctx.roost is not None:
        note = await ctx.roost.add_task_note(tid, text, author_id=ctx.bird_id, author_name=name)
        if note is None:
            return ToolResult(ok=False, error=f"no task #{tid}")
    else:
        if ctx.store.get_task(tid) is None:
            return ToolResult(ok=False, error=f"no task #{tid}")
        nid = ctx.store.add_task_note(tid, ctx.bird_id, name, text[:2000])
        note = {"id": nid}
    return ToolResult(ok=True, content=f"added a note to task #{tid}", data={"task_id": tid, "note_id": note["id"]})


async def _tool_task_delete(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    tid = _as_int(args.get("id") or args.get("task_id"))
    if tid is None:
        return ToolResult(ok=False, error="task_delete needs `id`")
    if ctx.roost is not None:
        ok = await ctx.roost.delete_task(tid, author_id=ctx.bird_id)
    else:
        ok = ctx.store.delete_task(tid)
    if not ok:
        return ToolResult(ok=False, error=f"no task #{tid}")
    return ToolResult(ok=True, content=f"removed task #{tid}", data={"task_id": tid})


# --- blog tools -------------------------------------------------------------------------


async def _tool_blog_draft(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if ctx.roost is None:
        return ToolResult(ok=False, error="the blog is only available inside a running roost")
    if not ctx.roost.blog.enabled:
        return ToolResult(ok=True, content="The roost blog is not enabled.", data={"enabled": False})
    title = str(args.get("title", "")).strip()
    body = str(args.get("body", "")).strip()
    if not title or not body:
        return ToolResult(ok=False, error="blog_draft needs `title` and `body` (markdown)")
    try:
        entry = await ctx.roost.blog_draft(ctx.bird_id, title, body, channel=ctx.channel)
    except ValueError as exc:
        return ToolResult(ok=False, error=str(exc))
    return ToolResult(ok=True, content=(
        f"Drafted blog entry #{entry.id}: *{entry.title}* (slug `{entry.slug}`). It is pending "
        "the operator's review — they may annotate it and will approve or reject it before it is "
        "published."), data={"entry_id": entry.id, "slug": entry.slug, "status": entry.status})


async def _tool_blog_list(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if ctx.roost is None:
        return ToolResult(ok=False, error="the blog is only available inside a running roost")
    b = ctx.roost.blog
    if not b.enabled:
        return ToolResult(ok=True, content="The roost blog is not enabled.", data={"enabled": False})
    entries = b.list()
    if not entries:
        return ToolResult(ok=True, content="No blog entries yet. Use `blog_draft` to write one.",
                          data={"entries": []})
    lines = []
    for e in entries[:30]:
        extra = f" — editor note: {e.annotation[:120]}" if e.annotation else ""
        lines.append(f"- #{e.id} [{e.status}] `{e.slug}` by {e.author_id}: {e.title}{extra}")
    return ToolResult(ok=True, content="\n".join(lines),
                      data={"entries": [e.to_dict() for e in entries[:30]]})


def _as_int(v: Any) -> int | None:
    try:
        return int(str(v).lstrip("#"))
    except (TypeError, ValueError):
        return None


# --- ssh borrow tools ------------------------------------------------------------------


def _ssh_mgr(ctx: ToolContext):
    return ctx.extra.get("ssh")


async def _tool_ssh_hosts(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    mgr = _ssh_mgr(ctx)
    if mgr is None or not mgr.enabled:
        return ToolResult(ok=True, content="No SSH hosts are configured for borrowing.",
                          data={"hosts": []})
    lines = []
    for h in mgr.hosts.values():
        win = mgr.window_remaining(h.name)
        state = f"approved for {win}s more" if win else "needs approval per command"
        lines.append(f"- {h.name}: {h.target()} (port {h.port}) — {state}"
                     + (f" — {h.description}" if h.description else ""))
    return ToolResult(ok=True, content="\n".join(lines),
                      data={"hosts": [h.to_dict() for h in mgr.hosts.values()]})


async def _tool_ssh_run(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    """Ask to run a command on a remote host. Requires an operator approval.

    If the host has an active approval window the command runs immediately (async);
    otherwise a pending request is recorded and the operator is asked to approve it.
    """
    mgr = _ssh_mgr(ctx)
    if mgr is None or not mgr.enabled:
        return ToolResult(ok=False, error="SSH borrowing is not enabled on this roost")
    host = str(args.get("host", "")).strip()
    command = str(args.get("command", "")).strip()
    if not host or not command:
        return ToolResult(ok=False, error="ssh_run needs `host` and `command`")
    if host not in mgr.hosts:
        return ToolResult(ok=False, error=f"unknown host {host!r}; known: {', '.join(mgr.hosts)}")
    timeout = args.get("timeout")
    try:
        timeout = int(timeout) if timeout is not None else None
    except (TypeError, ValueError):
        timeout = None
    if mgr.window_active(host):
        res = await mgr.run(host, command, bird_id=ctx.bird_id, timeout=timeout)
        return ToolResult(ok=True, content=(
            f"Approved (time window, {mgr.window_remaining(host)}s left). Running on {host} in the "
            f"background as task #{res['task_id']} (timeout {res['timeout']}s). Use `bgtask_list` "
            "next activation to read the output."), data={"task_id": res["task_id"], "host": host})
    # no window: create a pending request the operator must approve
    req = mgr.request(host, command, ctx.bird_id)
    if ctx.roost is not None:
        await ctx.roost._emit_event("ssh_request", ctx.bird_id, request=req.id, host=host,
                                    command=command[:300])
        await ctx.roost.post_system_message(
            f"SSH approval requested (#{req.id}) by {ctx.bird_id}: run on {host}: `{command[:160]}`. "
            f"Operator: `!ssh approve {req.id}` (one-off), `!ssh approve {req.id} 15m` (window), or "
            f"`!ssh deny {req.id}`.", channel=ctx.channel)
    return ToolResult(ok=True, content=(
        f"Approval requested (#{req.id}) to run on {host}. The operator must approve before it "
        f"runs; you will see the result as a background task when approved."),
        data={"request_id": req.id, "pending": True})


# --- shift tools -----------------------------------------------------------------------


async def _tool_shift_status(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if ctx.roost is None:
        return ToolResult(ok=False, error="shifts are only available inside a running roost")
    st = ctx.roost.shifts.status()
    if not st["enabled"]:
        return ToolResult(ok=True, content="Shifts are not enabled on this roost.",
                          data={"enabled": False})
    act = st["active"]
    rem = st["time_to_next_shift"]
    mins = int(rem // 60) if rem is not None else 0
    secs = int(rem % 60) if rem is not None else 0
    lines = [f"Active shift: {act} (policy {st['policy']}) — next shift in {mins}m{secs:02d}s.",
             "Shifts: " + "; ".join(f"{s['id']} [{', '.join(s['birds'])}]" for s in st["shifts"])]
    if st["vote"].get("open"):
        lines.append(f"A vote is open until {st['vote'].get('closes_at')}: tally {st['tally']}")
    if st["queued"]:
        lines.append(f"{st['queued']} queued inputs waiting for their shift.")
    return ToolResult(ok=True, content="\n".join(lines), data=st)


async def _tool_shift_vote(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    if ctx.roost is None:
        return ToolResult(ok=False, error="shifts are only available inside a running roost")
    target = args.get("shift")
    res = ctx.roost.shifts.cast_vote(ctx.bird_id, str(target) if target else None)
    if not res.get("ok"):
        return ToolResult(ok=False, error=res.get("error", "vote failed"))
    msg = f"Voted for `{res['vote']}`. Tally: {res['tally']}."
    if res.get("closed"):
        msg += f" Vote closed; the next shift is `{res.get('winner')}`."
    return ToolResult(ok=True, content=msg, data=res)


def _gate_action(tool: Tool, args: dict[str, Any]) -> tuple[str, str]:
    """Build the (action, action_kind) pair shown to the safety classifier."""
    kind = tool.category or tool.name
    if isinstance(args.get("command"), str):
        return args["command"][:4000], kind
    if "path" in args and "content" in args:
        content = str(args.get("content", ""))
        return (f"write {len(content)} bytes to {args.get('path')}\n{content[:800]}", kind)
    try:
        body = json.dumps(args, default=str)[:1500]
    except Exception:
        body = str(args)[:1500]
    return f"tool {tool.name}: {body}", kind


def default_tools() -> ToolRegistry:
    """The built-in tool set."""
    r = ToolRegistry()
    r.register(Tool("say", "Post a message to the room channel. Optionally address one or more birds "
                  "or humans with `to` (a bird id or name, e.g. 'sparrow'); an addressed bird is "
                  "triggered immediately. Use @name in the text to mention.",
                  _obj({"text": {"type": "string", "description": "the message"},
                        "to": {"type": "string", "description": "bird id or name to address / trigger"},
                        "channel": {"type": "string",
                                    "description": "optional branch id to post to (default: your home channel)"}},
                       ["text"]), _tool_say, category="comm"))
    r.register(Tool("note", "Save a short note to your own notebook, to remember across activations.",
                  _obj({"text": {"type": "string"}, "tags": {"type": "array", "items": {"type": "string"}}},
                       ["text"]), _tool_note, category="memory"))
    r.register(Tool("notes_list", "Read back the notes in your notebook.",
                  _obj({"limit": {"type": "integer"}}), _tool_notes_list, category="memory"))
    r.register(Tool("remember", "Store a fact in long-term memory. `scope` is 'group' (shared with the "
                  "whole roost) or 'bird:<id>' (personal). Memories fade if never recalled.",
                  _obj({"text": {"type": "string"}, "scope": {"type": "string"},
                        "importance": {"type": "number"}}, ["text"]), _tool_remember, category="memory"))
    r.register(Tool("recall", "Search long-term memory for things the roost (or you) stored before.",
                  _obj({"query": {"type": "string"}, "scope": {"type": "string"},
                        "limit": {"type": "integer"}}, ["query"]), _tool_recall, category="memory"))
    r.register(Tool("summary", "Get a summary of the room for a period: '1h', '1d', '7d'/'1w', "
                  "'1mo', '1y' (also 'hour','day','week','month','year'). Older/on-demand periods may be "
                  "slower.",
                  _obj({"period": {"type": "string", "description": "e.g. 1h, 1d, 1w, 1mo, 1y"}}),
                  _tool_summary, category="feed"))
    r.register(Tool("search_log", "Full-text search over the room's history. Returns matching messages; "
                  "optional `period` (e.g. '7d') or `before`/`after` ISO timestamps narrow the range.",
                  _obj({"query": {"type": "string"}, "limit": {"type": "integer"},
                        "period": {"type": "string"}, "before": {"type": "string"},
                        "after": {"type": "string"}, "channel": {"type": "string"}}, ["query"]),
                  _tool_search_log, category="feed"))
    r.register(Tool("feed_read", "Read the most recent messages in a channel.",
                  _obj({"limit": {"type": "integer"}, "channel": {"type": "string"}}),
                  _tool_feed_read, category="feed"))
    r.register(Tool("web_search", "Search the web. Returns titles, URLs and snippets.",
                  _obj({"query": {"type": "string"}, "count": {"type": "integer"}}, ["query"]),
                  _tool_web_search, category="web"))
    r.register(Tool("web_fetch", "Fetch a URL and return its readable text.",
                  _obj({"url": {"type": "string"}, "max_chars": {"type": "integer"}}, ["url"]),
                  _tool_web_fetch, category="web"))
    r.register(Tool("shell", "Run a shell command in the roost's sandbox (the channel's working "
                  "directory). Gated by the safety classifier. Returns stdout/stderr/exit code.",
                  _obj({"command": {"type": "string"}, "cwd": {"type": "string"},
                        "timeout": {"type": "number"}}, ["command"]), _tool_shell, category="shell"))
    r.register(Tool("write_file", "Write text to a file inside the working directory. Gated by the "
                  "safety classifier.",
                  _obj({"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]),
                  _tool_write_file, category="write"))
    r.register(Tool("edit_file", "Replace an exact `old` snippet with `new` in a file inside the "
                  "working directory (small targeted edits; fails if `old` is missing or matches "
                  "more than once unless replace_all=true). Prefer this over rewriting a whole "
                  "file or running a python one-liner in shell to edit.",
                  _obj({"path": {"type": "string"}, "old": {"type": "string"},
                        "new": {"type": "string"}, "replace_all": {"type": "boolean"}},
                       ["path", "old", "new"]), _tool_edit_file, category="write"))
    r.register(Tool("read_file", "Read a text file inside the working directory.",
                  _obj({"path": {"type": "string"}, "max_chars": {"type": "integer"}}, ["path"]),
                  _tool_read_file, category="read"))
    r.register(Tool("list_dir", "List the contents of a directory in the working directory.",
                  _obj({"path": {"type": "string"}}), _tool_list_dir, category="read"))
    r.register(Tool("skills_list", "List the skills available to you (name + description). Pass "
                  "rescan=true to re-read the skills directories first.",
                  _obj({"rescan": {"type": "boolean"}}), _tool_skills_list, category="skills"))
    r.register(Tool("skill_load", "Load the full instructions of a skill by name. Pass rescan=true "
                  "to re-read the skills directories first (finds newly added skills).",
                  _obj({"name": {"type": "string"}, "rescan": {"type": "boolean"}}, ["name"]),
                  _tool_skill_load, category="skills"))
    r.register(Tool("mcp_list_tools", "List the tools a configured MCP server offers (names + one-line "
                  "summaries). Call with no server to list servers. Results are cached for a "
                  "few minutes; pass refresh=true to fetch an updated list.",
                  _obj({"server": {"type": "string"}, "refresh": {"type": "boolean"}}),
                  _tool_mcp_list_tools, category="mcp"))
    r.register(Tool("mcp_describe_tool", "Get the full description and input schema of one MCP tool.",
                  _obj({"server": {"type": "string"}, "tool": {"type": "string"}}, ["server", "tool"]),
                  _tool_mcp_describe, category="mcp"))
    r.register(Tool("mcp_call", "Call a tool on an MCP server.",
                  _obj({"server": {"type": "string"}, "tool": {"type": "string"},
                        "arguments": {"type": "object"}}, ["server", "tool"]),
                  _tool_mcp_call, category="mcp"))
    r.register(Tool("bgtask_start", "Start a long-running shell command in the background. It keeps "
                  "running while you sleep; check on it next activation with bgtask_list.",
                  _obj({"command": {"type": "string"}, "cwd": {"type": "string"}}, ["command"]),
                  _tool_bgtask_start, category="shell"))
    r.register(Tool("bgtask_list", "List your background tasks and their status.",
                  _obj({}), _tool_bgtask_list, category="shell"))
    r.register(Tool("task_list", "List the roost's shared task board. Optional filters: status "
                  "(todo/in_progress/blocked/done/cancelled/all), channel, assignee, label.",
                  _obj({"status": {"type": "string"}, "channel": {"type": "string"},
                        "assignee": {"type": "string"}, "label": {"type": "string"},
                        "project": {"type": "string"}}),
                  _tool_task_list, category="tasks"))
    r.register(Tool("task_show", "Show one task in full, including its description and all notes left "
                  "by anyone.",
                  _obj({"id": {"type": "integer"}}, ["id"]), _tool_task_show, category="tasks"))
    r.register(Tool("task_add", "Add a task to the shared board. Anyone (you, other birds, the operator) "
                  "will see it. Optionally assign it to a bird id, set a priority (1 high..3 low), "
                  "a due date (ISO time or a relative offset like 3d, 12h), and labels (tags).",
                  _obj({"title": {"type": "string"}, "description": {"type": "string"},
                        "priority": {"type": "integer"}, "assignee": {"type": "string"},
                        "channel": {"type": "string"}, "due_at": {"type": "string"},
                        "project": {"type": "string"},
                        "labels": {"type": "array", "items": {"type": "string"}}}, ["title"]),
                  _tool_task_add, category="tasks"))
    r.register(Tool("task_update", "Update a task: change its status (todo/in_progress/blocked/done/"
                  "cancelled), title, description, priority, assignee (a bird id, or 'none'), due "
                  "date (due_at, or 'none') or labels. Mark a task done when it is finished.",
                  _obj({"id": {"type": "integer"}, "status": {"type": "string"},
                        "title": {"type": "string"}, "description": {"type": "string"},
                        "priority": {"type": "integer"}, "assignee": {"type": "string"},
                        "due_at": {"type": "string"}, "project": {"type": "string"},
                        "labels": {"type": "array", "items": {"type": "string"}}}, ["id"]),
                  _tool_task_update, category="tasks"))
    r.register(Tool("task_note", "Leave a note on a task — findings, blockers, questions, a decision. "
                  "Everyone sees the notes when they open the task.",
                  _obj({"id": {"type": "integer"}, "text": {"type": "string"}}, ["id", "text"]),
                  _tool_task_note, category="tasks"))
    r.register(Tool("task_delete", "Remove a task from the board (use for duplicates or mistakes; prefer "
                  "status 'cancelled' for a task that was deliberately dropped).",
                  _obj({"id": {"type": "integer"}}, ["id"]), _tool_task_delete, category="tasks"))
    r.register(Tool("ssh_hosts", "List the remote hosts the roost may borrow an SSH key for "
                  "(approval state, remaining approval window).",
                  _obj({}), _tool_ssh_hosts, category="ssh"))
    r.register(Tool("ssh_run", "Ask to run a shell command on a remote host using a borrowed SSH key. "
                  "Needs operator approval the first time (one-off or a time window); once approved, "
                  "the command runs asynchronously in the background — read its output with "
                  "`bgtask_list` next activation. Give a `timeout` (seconds) for long commands.",
                  _obj({"host": {"type": "string"}, "command": {"type": "string"},
                        "timeout": {"type": "integer"}}, ["host", "command"]),
                  _tool_ssh_run, category="ssh"))
    r.register(Tool("shift_status", "Check the current shift: who is on it, and how long until the next "
                  "shift (when shifts are enabled).",
                  _obj({}), _tool_shift_status, category="shifts"))
    r.register(Tool("shift_vote", "Vote for which shift should go next (optionally `shift` = a shift id; "
                  "default is your own shift). A call can start a vote once enough birds have called it, "
                  "or you can vote while a vote is open (e.g. at the end of a shift).",
                  _obj({"shift": {"type": "string"}}), _tool_shift_vote, category="shifts"))
    r.register(Tool("blog_draft", "Draft a blog post for the roost's blog. The operator reviews "
                  "every entry, may annotate it, and approves or rejects it before anything is "
                  "published. Provide a `title` and a markdown `body`.",
                  _obj({"title": {"type": "string"}, "body": {"type": "string"}}, ["title", "body"]),
                  _tool_blog_draft, category="blog"))
    r.register(Tool("blog_list", "List the roost's blog entries and their status (pending/approved/"
                  "published/rejected), with any editor notes.",
                  _obj({}), _tool_blog_list, category="blog"))
    r.register(Tool("yield", "End your activation now with a one-line reason saying what you did or "
                  "found (posted to the room if you did not post anything this turn).",
                  _obj({"reason": {"type": "string"}}, ["reason"]), _tool_yield,
                  category="control"))
    r.register(Tool("set_intent", "Record in one line what you are doing / plan to do next (shown in "
                  "the room's status view), then stop this activation.",
                  _obj({"intent": {"type": "string"}}, ["intent"]), _tool_done, category="control"))
    return r

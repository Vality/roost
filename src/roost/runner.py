"""Activation runner: one bird's timed tool-call loop."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .config import RoostConfig
from .context import BuiltContext, ContextBuilder, count_tokens
from .health import DegeneracyDetector
from .models import (
    ActivationResult,
    ChatMessage,
    ContentBlock,
    Message,
    ModelRequest,
    ModelTurn,
    ToolResult,
    TurnDigest,
    utcnow,
)
from .providers import ProviderError, ProviderRouter
from .store import Store
from .tools import ToolContext, ToolRegistry

log = logging.getLogger("roost.runner")

MUTATING_TOOLS = {"say", "write_file", "edit_file", "shell", "bgtask_start", "note", "remember",
                  "task_add", "task_update", "task_note", "task_delete", "shift_vote",
                  "ssh_run", "blog_draft"}
#: tools that count as *progress* (real work) for the degeneracy detector — talking
#: (`say`) is not progress on its own, so a bird that only repeats itself in the room
#: still trips the detector (v0.6.0).
PROGRESS_TOOLS = MUTATING_TOOLS - {"say"} | {"web_fetch", "web_search"}


def _human_span(seconds: int) -> str:
    """A short human duration: 45s, 5m, 2h30m, 1d."""
    secs = max(0, int(seconds))
    if secs < 60:
        return f"{secs}s"
    mins, _ = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m"
    hours, rem_m = divmod(mins, 60)
    if hours < 24:
        return f"{hours}h{rem_m:02d}m" if rem_m else f"{hours}h"
    days, rem_h = divmod(hours, 24)
    return f"{days}d{rem_h:02d}h" if rem_h else f"{days}d"


@dataclass
class ActivationHooks:
    """Callbacks the runner uses to reach the rest of the roost (keeps the runner decoupled)."""

    post_message: Any = None  # async (channel, author_type, author_id, author_name, text, ...) -> Message
    post_system: Any = None  # async (text, channel) -> Message (a roost notice, not a bird message)
    emit_event: Any = None  # async (kind, bird_id, **data) -> None
    update_state: Any = None  # async (bird_id, **fields) -> None
    tool_context_extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ActivationInput:
    bird_id: str
    trigger: str
    reason: str = "nudge"
    trigger_content: list[ContentBlock] | None = None
    from_bird: str | None = None
    force: bool = False  # explicit @mention / command ignores pause
    task_id: int | None = None  # the task this activation works on (its project picks the workspace)


class AgentRunner:
    """Drives one activation of a bird against the provider and tool registry."""

    def __init__(self, store: Store, cfg: RoostConfig, router: ProviderRouter,
                 tools: ToolRegistry, builder: ContextBuilder,
                 detector: DegeneracyDetector | None = None,
                 hooks: ActivationHooks | None = None):
        self.store = store
        self.cfg = cfg
        self.router = router
        self.tools = tools
        self.builder = builder
        self.detector = detector or DegeneracyDetector(
            window=cfg.run.degenerate_window, threshold=cfg.run.degenerate_threshold)
        self.hooks = hooks or ActivationHooks()
        self._locks: dict[str, asyncio.Lock] = {}
        self._cancels: dict[str, asyncio.Event] = {}
        # global cap on simultaneously running activations (across all birds and all
        # triggers: scheduler, @mention, commands). Mention cascades cannot bypass it, so
        # a small local endpoint never sees more concurrent model requests than this.
        cap = int(getattr(cfg.run, "concurrent_max", 0) or 0)
        self._global_cap = cap
        self._active = 0
        self._cap_waiters: list[asyncio.Future] = []

    def lock(self, bird_id: str) -> asyncio.Lock:
        if bird_id not in self._locks:
            self._locks[bird_id] = asyncio.Lock()
        return self._locks[bird_id]

    def cancel_event(self, bird_id: str) -> asyncio.Event:
        if bird_id not in self._cancels:
            self._cancels[bird_id] = asyncio.Event()
        return self._cancels[bird_id]

    def request_cancel(self, bird_id: str) -> None:
        self.cancel_event(bird_id).set()

    async def _acquire_slot(self) -> None:
        """Wait for a global activation slot (no-op when concurrent_max <= 0)."""
        if self._global_cap <= 0:
            return
        while self._active >= self._global_cap:
            fut: asyncio.Future = asyncio.get_running_loop().create_future()
            self._cap_waiters.append(fut)
            await fut
        self._active += 1

    def _release_slot(self) -> None:
        if self._global_cap <= 0:
            return
        self._active = max(0, self._active - 1)
        if self._cap_waiters and self._active < self._global_cap:
            fut = self._cap_waiters.pop(0)
            if not fut.done():
                fut.set_result(None)

    # --- helpers ----------------------------------------------------------------------

    def _activation_channel(self, home: str, task_id: int | None) -> str:
        """The room this activation talks in (#188 slice 3).

        A task belongs to a project; a project may name a room (`projects.room`) — the
        channel where its work is discussed. That room replaces the bird's home channel
        for the whole activation (say, posts, the prompt's channel context). Falls back
        to `home` when there is no task, no project room, or the room is not a known
        channel."""
        if task_id is None:
            return home
        try:
            t = self.store.get_task(int(task_id))
            p = self.store.get_project(t.project) if (t is not None and t.project) else None
        except Exception:
            return home
        room = getattr(p, "room", None) if p is not None else None
        return room if (room and self.cfg.channel(room) is not None) else home

    def _tool_context(self, bird_id: str, channel: str,
                      task_id: int | None = None) -> ToolContext:
        return ToolContext(store=self.store, cfg=self.cfg, bird_id=bird_id, channel=channel,
                           roost=self.hooks.tool_context_extra.get("roost"),
                           extra=dict(self.hooks.tool_context_extra), task_id=task_id)

    def _activation_workspace(self, bird_id: str, task_id: int | None = None):
        """The workspace an activation of `bird_id` runs in (#188).

        Precedence mirrors ToolContext.workspace(): the task's project workspace (by
        `projects.workspace`, else the legacy `projects.root` as an ad-hoc workspace) >
        bird.workspace > channel.workspace > None. Used for the tool allowlist and the
        model route, so both agree with what the tools themselves see."""
        if task_id is not None:
            try:
                t = self.store.get_task(int(task_id))
                p = self.store.get_project(t.project) if (t is not None and t.project) else None
            except Exception:
                p = None
            if p is not None:
                if getattr(p, "workspace", None):
                    ws = self.cfg.workspace(p.workspace)
                    if ws is not None:
                        return ws
                if getattr(p, "root", None):
                    from .config import WorkspaceConfigModel
                    return WorkspaceConfigModel(id=f"project-{p.id}", root=p.root)
        b = self.cfg.bird(bird_id)
        if b is None:
            return None
        ws = self.cfg.workspace(getattr(b, "workspace", None))
        if ws is None:
            ch = self.cfg.channel(b.channel)
            if ch is not None and ch.workspace:
                ws = self.cfg.workspace(ch.workspace)
        return ws

    def _model_for(self, bird_id: str,
                   task_id: int | None = None) -> tuple[str, int, float | None, str]:
        """Return (model_ref, max_output_tokens, temperature, thinking) for a bird."""
        b = self.cfg.bird(bird_id)
        model = (b.model if b and b.model else None)
        if not model:
            # a workspace may pin the model route its birds use (a task's project
            # workspace included, #188)
            ws = self._activation_workspace(bird_id, task_id)
            model = ws.model if (ws is not None and ws.model) else None
        model = model or self.cfg.default_model
        prov, _ = self.cfg.route(model)
        mout = (b.max_output_tokens if b and b.max_output_tokens else None) or prov.max_output_tokens
        temp = b.temperature if b else None
        thinking = (b.thinking if b else "off") or "off"
        return model, mout, temp, thinking

    def _check_hooks(self):
        return self.hooks

    async def _set_state(self, bird_id: str, **fields: Any) -> None:
        self.store.update_bird_state(bird_id, **fields)
        if self.hooks.update_state:
            try:
                await self.hooks.update_state(bird_id, **fields)
            except Exception:
                log.exception("update_state hook failed")

    async def _event(self, kind: str, bird_id: str, **data: Any) -> None:
        self.store.add_event(kind, bird_id, **data)
        if self.hooks.emit_event:
            try:
                await self.hooks.emit_event(kind, bird_id, **data)
            except Exception:
                log.exception("emit_event hook failed")

    async def _emit_activity(self, kind: str, bird_id: str, **data: Any) -> None:
        """Optional live-feed emission for in-progress activity (tool calls, reasoning)."""
        if self.hooks.emit_event:
            try:
                await self.hooks.emit_event("activity", bird_id, activity=kind, **data)
            except Exception:
                pass

    # --- the activation ---------------------------------------------------------------

    async def activate(self, inp: ActivationInput) -> ActivationResult:
        """Run one activation of `inp.bird_id`.

        The loop continues while the model calls tools, until it yields, the
        activation time budget runs out (with a warning injected ahead of time),
        or the turn/call caps are reached.
        """
        bird_id = inp.bird_id
        started = time.monotonic()
        res = ActivationResult(bird_id=bird_id)
        bcfg = self.cfg.bird(bird_id)
        if bcfg is None:
            res.activated = False
            res.outcome = "error"
            res.error = "unknown bird"
            return res
        st = self.store.get_bird_state(bird_id)
        if st and st.paused and not inp.force:
            res.activated = False
            res.outcome = "paused"
            return res

        lock = self.lock(bird_id)
        if lock.locked():
            res.activated = False
            res.outcome = "skipped"
            res.error = "already running"
            return res
        # global activation cap: wait for a slot before touching the model
        await self._acquire_slot()
        try:
            async with lock:
                cancel = self.cancel_event(bird_id)
                cancel.clear()
                try:
                    await self._run_loop(inp, res, started, cancel)
                except asyncio.CancelledError:
                    res.outcome = "cancelled"
                    raise
                except ProviderError as exc:
                    res.outcome = "error"
                    res.error = str(exc)
                    log.warning("activation of %s failed: %s", bird_id, exc)
                    await self._set_state(bird_id, state="idle",
                                          error_count=(st.error_count if st else 0) + 1)
                    await self._event("activation_error", bird_id, error=str(exc))
                except Exception as exc:  # never let an activation crash the scheduler
                    log.exception("activation of %s crashed", bird_id)
                    res.outcome = "error"
                    res.error = f"{type(exc).__name__}: {exc}"
                    await self._set_state(bird_id, state="idle")
                    await self._event("activation_error", bird_id, error=res.error)
                finally:
                    res.duration_ms = int((time.monotonic() - started) * 1000)
                    await self._emit_activity("activation_end", bird_id, outcome=res.outcome,
                                              duration_ms=res.duration_ms)
        finally:
            self._release_slot()
        return res

    async def _run_loop(self, inp: ActivationInput, res: ActivationResult, started: float,
                        cancel: asyncio.Event) -> None:
        bird_id = inp.bird_id
        bcfg = self.cfg.bird(bird_id)
        channel = self._activation_channel(bcfg.channel if bcfg else "general", inp.task_id)
        run_cfg = self.cfg.run
        model_ref, max_out, temp, thinking = self._model_for(bird_id, inp.task_id)

        ws = self._activation_workspace(bird_id, inp.task_id)
        tool_specs = self.tools.specs_for(bcfg.tools if bcfg else ["*"],
                                          workspace_tools=(ws.tools if ws is not None else None))
        schema_tokens = count_tokens(json.dumps([
            {"name": t.name, "description": t.description, "parameters": t.parameters or {}}
            for t in tool_specs])) if tool_specs else 0
        out_reserve = max(int(max_out or 0), 0)
        now = datetime.now(UTC)
        built: BuiltContext = self.builder.build(
            bird_id, inp.trigger, now=now, trigger_content=inp.trigger_content,
            reserve_tokens=schema_tokens + out_reserve)
        # remember whether a discovery hint was shown in THIS prompt (so we consume only that)
        shown_hint = bool(built.zone_text.get("hint"))
        # prompt tokens are summed per turn from the provider's usage report (each turn
        # resends the whole conversation + tool schema, so a multi-turn activation's real
        # prompt spend is the sum over turns, not the size of the first context build).
        # `built.tokens` is only a fallback for providers that report no usage.
        await self._set_state(bird_id, state="thinking")

        # the conversation for the model: a bundle user message + the trigger user message
        messages: list[ChatMessage] = [
            ChatMessage(role="user", content=built.messages[0].text()),
            ChatMessage(role="user", content=built.messages[-1].content),
        ]
        tool_ctx = self._tool_context(bird_id, channel, task_id=inp.task_id)
        # --- context-window accounting ------------------------------------------------
        # The context builder reserved room for the tool schema and the reply when it
        # sized the prompt; as tool results accumulate over turns the conversation can
        # still creep past the endpoint window, so estimate the full per-turn request
        # and trim the oldest tool results before a turn would overrun.
        window = int(self.cfg.context_size_for(model_ref) or 0)

        def _turn_tokens() -> int:
            total = count_tokens(built.system) + schema_tokens + out_reserve
            for m in messages:
                total += count_tokens(m.text()) + 4
            return total

        def _fit_window() -> int:
            """Trim old tool results (and, if still needed, the oldest non-seed
            messages) until the next request fits the endpoint window.

            Tool messages are truncated in place rather than removed so every
            assistant tool_call keeps its matching tool_call_id. Returns how many
            tokens were trimmed."""
            if window <= 0:
                return 0
            trimmed = 0
            over = _turn_tokens() - window
            if over <= 0:
                return 0
            limit = 400  # chars kept per trimmed tool result
            for m in messages:
                if over <= 0:
                    break
                if m.role == "tool" and len(m.text()) > limit:
                    before = count_tokens(m.text()) + 4
                    m.content = m.text()[:limit] + "\n...[trimmed to fit the context window]"
                    over -= before - (count_tokens(m.text()) + 4)
            # still over: drop the oldest assistant/tool exchanges (never the two seed
            # user messages at the start)
            while over > 0 and len(messages) > 2:
                oldest = messages[2]
                over -= count_tokens(oldest.text()) + 4
                trimmed += count_tokens(oldest.text()) + 4
                messages.pop(2)
                # drop its matching tool results / assistant turn too
                if oldest.role == "assistant" and oldest.tool_calls:
                    ids = {tc.id for tc in oldest.tool_calls}
                    while len(messages) > 2 and messages[2].role == "tool" and messages[2].tool_call_id in ids:
                        over -= count_tokens(messages[2].text()) + 4
                        messages.pop(2)
            return trimmed


        budget_s = float(run_cfg.activation_seconds)
        deadline = started + budget_s
        warned = False
        posts_this_activation: list[Message] = []
        yield_reason = ""
        report_asked = False
        budget_bumped = False
        act_asked = False
        acted = False
        progressed = False
        text_acc: list[str] = []
        max_turns = run_cfg.max_turns_per_activation
        total_calls = 0
        max_calls = run_cfg.max_tool_calls_per_activation
        # a local model can get stuck emitting tool calls with malformed arguments
        # (observed: ten turns of `shell {}` in one activation, burning 257 s and the
        # whole turn budget with nothing done). Count turns whose every tool call
        # failed on a missing/malformed/garbled argument; nudge once, then stop. The
        # total counts across the activation (not just consecutive turns): observed
        # 21:26 UTC — bad calls interleaved with a valid `echo` reset a strict streak
        # and the activation ran to the 10-turn cap (562 s).
        malformed_total = 0
        malformed_nudged = False
        # turn-digest collectors: what this activation did, for the bird's next prompt
        tools_seen: list[str] = []
        task_changes: list[str] = []
        # owner directive: think blocks are passed through to the client only when the
        # bird has thinking enabled; the full reasoning text always goes to the event log.
        include_thinking = bool(thinking) and thinking not in ("off", "")
        last_reasoning = ""

        for turn_idx in range(max_turns):
            remaining = deadline - time.monotonic()
            if cancel.is_set():
                res.outcome = "cancelled"
                break
            if remaining <= 0:
                res.outcome = "timeout"
                break
            # near the turn cap: tell the bird to wrap up and say something (unless it already did)
            silent = not any(m.author_type == "bird" and m.author_id == bird_id
                             for m in posts_this_activation)
            if silent and turn_idx == max_turns - 2:
                messages.append(ChatMessage(role="user", content=(
                    "[TIME NOTICE] You have 2 turns left in this activation and have not posted to the "
                    "room yet. Post your findings or ask your question now with `say` (or plain text).")))
            elif turn_idx == max_turns - 1:
                messages.append(ChatMessage(role="user", content=(
                    "[TIME NOTICE] This is your last turn in this activation. If you have anything to "
                    "report or say, post it now with `say` (or plain text), then stop.")))
            # expiry warning, injected once, before the budget actually runs out
            if not warned and remaining <= run_cfg.warning_seconds:
                warned = True
                warn = (f"[TIME NOTICE] Your activation budget is nearly used up (~{int(remaining)}s left). "
                        "Wrap up: post anything important now (say) and stop calling tools, or start a "
                        "background task if there is longer work to do.")
                messages.append(ChatMessage(role="user", content=warn))

            _fit_window()
            req = ModelRequest(
                model=model_ref, system=built.system, messages=messages, tools=tool_specs,
                max_tokens=max_out, temperature=temp, thinking=thinking)
            turn_cap = float(getattr(run_cfg, "turn_timeout_seconds", 180.0) or 180.0)
            turn_timeout = max(1.0, min(remaining, turn_cap))
            try:
                turn: ModelTurn = await asyncio.wait_for(
                    self.router.turn(req, deadline=time.monotonic() + turn_timeout),
                    timeout=turn_timeout)
            except TimeoutError:
                # The per-turn cap fired while the activation budget still has room
                # (observed 10:39 UTC: a cold ~60k-token turn on the local keeper took
                # longer than the 600 s cap; all three birds ended with turns=0,
                # tokens=0). Retry this turn once with the remaining budget instead of
                # ending the activation empty-handed; if the retry also runs out, the
                # whole budget is spent and the activation ends as a timeout.
                res.capped_attempts += 1
                retry_left = deadline - time.monotonic()
                if retry_left > 1.0 and turn_idx < max_turns - 1:
                    res.retried_turns += 1
                    await self._emit_activity("turn_timeout", bird_id)
                    try:
                        turn = await asyncio.wait_for(
                            self.router.turn(req, deadline=time.monotonic() + retry_left),
                            timeout=retry_left)
                    except TimeoutError:
                        res.capped_attempts += 1
                        turn = None
                else:
                    turn = None
                if turn is None:
                    res.outcome = "timeout"
                    await self._emit_activity("timeout", bird_id,
                                              capped_attempts=res.capped_attempts)
                    break
            res.turns += 1
            res.usage.prompt_tokens += turn.usage.prompt_tokens
            res.usage.completion_tokens += turn.usage.completion_tokens
            res.usage.cached_tokens += turn.usage.cached_tokens
            if turn.raw.get("loop_stopped"):
                await self._emit_activity("loop_stopped", bird_id,
                                          reason=str(turn.raw.get("loop_stopped"))[:200])
            if turn.reasoning:
                last_reasoning = turn.reasoning
                # the full thought goes into the event log (owner directive); clients
                # with thinking enabled also get it attached to the posted message.
                self.store.add_event("thought", bird_id, text=turn.reasoning)
                await self._emit_activity("thought", bird_id, text=turn.reasoning[:800])
                # the reasoning is carried on this turn's assistant message (its
                # `reasoning` field -> `reasoning_content`), never as a separate assistant
                # text message: a literal "<reasoning>...</reasoning>" text message makes
                # chat templates (e.g. DeepSeek-V4.1) render a malformed turn
            turn_reasoning = turn.reasoning or ""

            # no tool calls: plain reply text is posted if the bird has not already
            # spoken through the `say` tool this activation; then the activation ends.
            if not turn.tool_calls:
                txt = (turn.text or "").strip()
                # A reasoning-model endpoint can spend the whole output budget on its
                # thinking and return no text and no tool calls (stop_reason max_tokens).
                # Give it one more turn with a larger budget instead of ending the
                # activation empty-handed.
                if (not txt and turn.stop_reason == "max_tokens" and not budget_bumped
                        and turn_idx < max_turns - 1):
                    budget_bumped = True
                    bumped = min(int(max_out * 2), int(max_out) + 2048)
                    max_out = bumped if bumped > int(max_out or 0) else max_out
                    if turn_reasoning:
                        messages.append(ChatMessage(role="assistant", content="",
                                                    reasoning=turn_reasoning))
                    messages.append(ChatMessage(role="user", content=(
                        "[BUDGET] Your reply hit the output token limit before you produced "
                        "an answer (the thinking may have used it all). Answer shorter now: "
                        "post your result with `say` or plain text, then stop.")))
                    res.usage.completion_tokens += 0
                    continue
                said_nothing = not any(m.author_type == "bird" and m.author_id == bird_id
                                       for m in posts_this_activation)
                # a plan-only announcement is not a result: push the bird once to act
                # (no tools yet) or to report what it actually found (tools already run)
                # instead of posting "I'll investigate ..." as if it were the finding
                if (txt and said_nothing and not act_asked
                        and turn_idx < max_turns - 1 and _looks_like_plan_only(txt)):
                    act_asked = True
                    messages.append(ChatMessage(role="assistant", content=txt,
                                                reasoning=turn_reasoning))
                    if res.tool_calls == 0:
                        messages.append(ChatMessage(role="user", content=(
                            "[ACT] You announced a plan but have not done anything yet. Do the "
                            "work now with your tools (read the files, run the check), then "
                            "post what you actually found with `say` or plain text.")))
                    else:
                        messages.append(ChatMessage(role="user", content=(
                            "[REPORT] You used tools this activation, then ended with a "
                            "statement of what you will do next. Post a one-line summary of "
                            "what you actually did or found now with `say` or plain text, "
                            "then stop.")))
                    continue
                if txt:
                    text_acc.append(txt)
                    if said_nothing:
                        post_meta = {"thinking": last_reasoning} if (include_thinking and last_reasoning) else None
                        msg = await self._post(channel, bird_id, txt, mentions=[], trigger=inp.reason,
                                               meta=post_meta)
                        if msg is not None:
                            posts_this_activation.append(msg)
                            res.messages.append(msg)
                        acted = True
                    else:
                        # already spoke this activation: keep the text as intent, don't double-post
                        self.store.update_bird_state(bird_id, intent=txt.replace("\n", " ")[:300])
                if not txt and res.tool_calls and not posts_this_activation and not report_asked \
                        and turn_idx < max_turns - 1:
                    # the bird did real work through tools, then stopped without saying
                    # anything. Give it one explicit wrap-up turn so the room hears what
                    # it did instead of the activation ending silently.
                    report_asked = True
                    messages.append(ChatMessage(role="user", content=(
                        "[REPORT] You used tools this activation but have not posted anything "
                        "to the room. Post a one-line summary of what you did or found now "
                        "with `say` (or plain text), then stop.")))
                    continue
                res.outcome = "done" if txt else res.outcome
                if not txt:
                    res.outcome = "yielded"
                break

            # record the assistant's tool-call message (with its reasoning, if any)
            messages.append(ChatMessage(role="assistant", content=turn.text or "",
                                        tool_calls=turn.tool_calls,
                                        reasoning=turn_reasoning))
            if turn.text and turn.text.strip():
                text_acc.append(turn.text.strip())
            yielded = False
            # the `say` tool posts through the roost facade; hand it the reasoning text of
            # this turn so the posted message carries the think block (when thinking is on)
            tool_ctx.extra["thinking"] = last_reasoning if include_thinking else ""
            turn_had_malformed = True
            for tc in turn.tool_calls:
                total_calls += 1
                res.tool_calls += 1
                if total_calls > max_calls:
                    result = ToolResult(ok=False, error="tool-call cap reached for this activation")
                else:
                    await self._emit_activity("tool_call", bird_id, tool=tc.name, args=tc.arguments)
                    result = await self.tools.execute(tc.name, tc.arguments, tool_ctx)
                if tc.name not in tools_seen:
                    tools_seen.append(tc.name)
                if result.ok and tc.name in _TASK_TOOLS:
                    task_changes.append(_task_change_line(tc.name, tc.arguments, result.data))
                if not result.ok:
                    # telemetry (31 Dec tool audit): a per-call failure record so the
                    # tool-error rate can be measured (kind='tool_error', tool+error)
                    self.store.add_event("tool_error", bird_id, tool=tc.name,
                                         error=(result.error or "failed")[:240])
                if result.ok or not _is_malformed_args_error(result.error):
                    turn_had_malformed = False
                if result.ok and tc.name in MUTATING_TOOLS:
                    acted = True
                if result.ok and tc.name in PROGRESS_TOOLS:
                    progressed = True
                if tc.name == "say" and result.ok:
                    mid = result.data.get("message_id")
                    if mid:
                        m = self.store.get_message(mid)
                        if m:
                            posts_this_activation.append(m)
                            res.messages.append(m)
                    acted = True
                if result.data.get("yield") and result.ok:
                    yielded = True
                    if tc.name == "yield":
                        yield_reason = str(result.data.get("reason") or "").strip()
                # a rejected `yield` (no reason) returns an error to the bird and lets
                # it continue its turn instead of ending the activation silently
                await self._emit_activity("tool_result", bird_id, tool=tc.name, ok=result.ok,
                                          preview=(result.content or result.error or "")[:300])
                payload = result.content if result.ok else f"ERROR: {result.error or 'failed'}"
                if result.ok and result.data:
                    extra = {k: v for k, v in result.data.items() if k not in ("blocks",)}
                    payload += "\n" + json.dumps(extra, default=str)[:2000]
                messages.append(ChatMessage(role="tool", content=payload, tool_call_id=tc.id,
                                            name=tc.name))
            if turn_had_malformed:
                malformed_total += 1
            if 2 <= malformed_total <= 3 and not malformed_nudged:
                # the model is emitting tool calls with malformed/empty arguments
                # (e.g. `shell {}`): give it one explicit correction ...
                malformed_nudged = True
                await self._emit_activity("malformed_args", bird_id, streak=malformed_total)
                messages.append(ChatMessage(role="user", content=(
                    "[TOOL ARGS] Your last tool calls had missing or malformed arguments "
                    "(e.g. `shell` with an empty `{}` or a wrong key). Each tool needs its "
                    "required argument — `shell` needs `{\"command\": \"...\"}`. Retry ONCE "
                    "with valid arguments; if you cannot, post a one-line note with `say` "
                    "and end the activation.")))
            elif malformed_total >= 4:
                # ... and if it keeps doing it, stop the activation instead of burning
                # the whole turn/time budget on identical invalid calls
                res.outcome = "malformed_tool_args"
                break
            if yielded:
                res.outcome = "yielded"
                break
            if time.monotonic() >= deadline:
                res.outcome = "timeout"
                break
            if res.turns >= max_turns:
                res.outcome = "max_turns"
        else:
            res.outcome = res.outcome if res.outcome != "done" else "max_turns"

        # A bird that worked (tools, files, tests) and then stopped without calling
        # `say` has still said something the room should hear. Once the loop is over and
        # the bird posted nothing this activation, its last line of text — or the reason
        # given to `yield` — becomes its one-line report instead of being discarded;
        # otherwise a full activation of real work leaves the room blind.
        if (res.outcome in ("yielded", "max_turns") and not posts_this_activation
                and (res.tool_calls or yield_reason)):
            last_text = next((t for t in reversed(text_acc) if t.strip()), "")
            report = yield_reason or last_text
            if report:
                report_meta = ({"thinking": last_reasoning}
                               if (include_thinking and last_reasoning) else None)
                msg = await self._post(channel, bird_id, report, mentions=[], trigger=inp.reason,
                                       meta=report_meta)
                if msg is not None:
                    posts_this_activation.append(msg)
                    res.messages.append(msg)
                    text_acc.append(report)
        # providers that report no usage at all: fall back to the local context estimate,
        # charged once per turn (each turn resends the same context plus tool results)
        if res.usage.prompt_tokens == 0 and res.turns > 0:
            res.usage.prompt_tokens = built.tokens * res.turns
        # if the loop ended without a final message and the bird only thought, keep its text as intent
        res.text = "\n".join(text_acc).strip()
        # a bird that ran out of budget without ever posting leaves the room blind: post a short
        # system notice so the humans/other birds know it was busy and what its intent was
        posted_any = any(m.author_type == "bird" and m.author_id == bird_id
                         for m in posts_this_activation)
        if not posted_any and res.outcome in ("timeout", "max_turns", "max_turns_exhausted",
                                              "malformed_tool_args"):
            # a bird whose turn ended in reasoning and tool calls but no visible text has
            # res.text == "" — the notice then read "Last intent: (none)" (seen 06:18 UTC
            # on the reasoning model). Fall back to the last reasoning line so the room
            # still learns what the activation was about.
            intent = res.text or (last_reasoning or "").strip()
            intent = " ".join(intent.split())
            budget_note = (f"[{bcfg.display_name() if bcfg else bird_id} ran out of its activation budget "
                           f"without posting. Last intent: {(intent or '(none)')[:200]}]")
            sys_msg = await self._post_system(channel, budget_note)
            if sys_msg is not None:
                res.messages.append(sys_msg)
            await self._event("budget_exhausted", bird_id, outcome=res.outcome)
        if res.outcome == "done" and not posts_this_activation and res.text:
            # model stopped with text but our earlier branch already posted it; nothing extra
            pass

        # --- degeneration + health bookkeeping -------------------------------------
        # what the bird "said" this activation: its final text, or — if it only spoke
        # through the `say` tool — the messages it posted (so a say-only loop is seen)
        said = res.text.strip() or "\n".join(m.text.strip() for m in posts_this_activation
                                              if m.text.strip())
        # An activation that failed before the model could produce anything (provider
        # HTTP error, transport outage, hard timeout) says nothing about the bird's
        # behaviour. Do not feed it to the degeneracy detector — otherwise a backend
        # outage looks like an empty, repetitive bird and puts the whole flock into
        # cooldown exactly when the endpoint comes back.
        infrastructure_failure = res.outcome in ("error", "timeout") and res.turns == 0
        if not infrastructure_failure:
            self.detector.record(bird_id, said, acted, progress=progressed,
                                 tool_calls=res.tool_calls)
        degenerate, reason = self.detector.score(bird_id)

        st = self.store.get_bird_state(bird_id)
        turns = (st.turn_count if st else 0) + 1
        score, why = self.detector.score(bird_id)
        updates: dict[str, Any] = {
            "state": "idle", "turn_count": turns, "last_active_at": utcnow(),
            "error_count": 0 if res.outcome != "error" else (st.error_count + 1 if st else 1),
            "degeneracy_score": round(score, 3),
        }
        if res.text and len(res.text) < 300:
            updates["intent"] = res.text.replace("\n", " ")[:300]
        if score >= run_cfg.degenerate_threshold:
            # cooldown: mark unhealthy; the scheduler skips until the cooldown passes.
            # v0.6.0: the cooldown grows with consecutive trips (exponential backoff, capped
            # at 8x the base) and a one-line notice is posted to the room explaining why
            # the bird has gone quiet and how to bring it back early.
            from datetime import timedelta
            trips = self._cooldown_trips(bird_id) + 1
            self.store.kv_set(f"cooldown_trips:{bird_id}", str(trips))
            base = max(1, int(run_cfg.cooldown_seconds))
            seconds = min(base * (2 ** (trips - 1)), base * 8)
            until = (datetime.now(UTC) + timedelta(seconds=seconds))
            self.store.kv_set(f"cooldown:{bird_id}", until.isoformat())
            updates["state"] = "cooldown"
            why_text = why or reason or "no progress"
            await self._event("degeneration", bird_id, score=round(score, 3),
                              reason=why_text, cooldown_until=until.isoformat(),
                              cooldown_seconds=seconds, trips=trips)
            notice = (f"[{bcfg.display_name() if bcfg else bird_id}] is taking a cooldown for "
                      f"{_human_span(seconds)} (degeneracy {score:.2f}: {why_text}). It will "
                      f"rejoin automatically at {until.strftime('%H:%M')} UTC, or sooner with "
                      f"`!resume {bird_id}` / `!clear {bird_id}`.")
            await self._post_system(channel, notice)
        await self._set_state(bird_id, **updates)
        # per-bird turn digest ("your recent turns" in the next prompt): why it woke,
        # what it did (tools, posts, task changes, errors), where it left off.
        try:
            self.store.add_turn_digest(TurnDigest(
                bird_id=bird_id, trigger=inp.reason or "nudge", outcome=res.outcome,
                turns=res.turns, tool_calls=res.tool_calls, tools=tools_seen,
                posts=[m.text for m in posts_this_activation if m.text],
                task_changes=task_changes,
                next_step=(res.text or yield_reason or "").strip()[:400],
                error=(res.error[:240] if res.error else None)))
        except Exception:
            log.exception("turn digest write failed")
        # stamp the wall time before accounting so usage/events carry a real duration
        res.duration_ms = int((time.monotonic() - started) * 1000)
        # token accounting per activation (for /api/metrics and `roost usage`)
        try:
            self.store.add_usage(bird_id, model_ref, prompt_tokens=res.usage.prompt_tokens,
                                 completion_tokens=res.usage.completion_tokens,
                                 cached_tokens=res.usage.cached_tokens,
                                 duration_ms=res.duration_ms, outcome=res.outcome,
                                 trigger=inp.reason)
        except Exception:
            log.exception("usage accounting failed")
        await self._event("activation", bird_id, outcome=res.outcome, turns=res.turns,
                          tool_calls=res.tool_calls, tokens=res.usage.total(),
                          duration_ms=res.duration_ms, score=round(score, 3),
                          capped_attempts=res.capped_attempts)
        # a discovery hint shown in this prompt is consumed (do not repeat it next time);
        # a hint the classifier adds *during* this activation stays pending for the next one
        if shown_hint:
            self.store.kv_set(f"hint:{bird_id}", "")
        if self.hooks.post_message and res.messages:
            pass

    def _cooldown_trips(self, bird_id: str) -> int:
        try:
            return int(self.store.kv_get(f"cooldown_trips:{bird_id}") or 0)
        except (TypeError, ValueError):
            return 0

    async def _post_system(self, channel: str, text: str) -> Message | None:
        """Post a roost notice (author_type `system`) to the room."""
        if self.hooks.post_system is not None:
            try:
                return await self.hooks.post_system(text, channel)
            except Exception:
                log.exception("post_system hook failed")
                return None
        if self.hooks.post_message is None:
            return None
        try:
            return await self.hooks.post_message(channel=channel, author_type="system",
                                                 author_id="system", author_name="roost",
                                                 text=text, mentions=[], trigger="system", meta={})
        except Exception:
            log.exception("post system hook failed")
            return None

    async def _post(self, channel: str, bird_id: str, text: str, mentions: list[str],
                    trigger: str = "nudge", meta: dict[str, Any] | None = None) -> Message | None:
        """Post a bird's message through the roost hook (or directly to the store)."""
        if self.hooks.post_message is not None:
            try:
                return await self.hooks.post_message(channel=channel, author_type="bird",
                                                     author_id=bird_id,
                                                     author_name=(self.cfg.bird(bird_id).display_name()
                                                                  if self.cfg.bird(bird_id) else bird_id),
                                                     text=text, mentions=mentions, trigger=trigger,
                                                     meta=meta or {})
            except Exception:
                log.exception("post_message hook failed")
        from .health import collapse_repeats
        cleaned = collapse_repeats(text or "")
        if not cleaned or not cleaned.strip():
            self.store.add_event("empty_post_dropped", bird_id, trigger=trigger or "")
            return None
        return self.store.add_message(Message(channel=channel, author_type="bird", author_id=bird_id,
                                              author_name=(self.cfg.bird(bird_id).display_name()
                                                           if self.cfg.bird(bird_id) else bird_id),
                                              text=cleaned, mentions=mentions, trigger=trigger,
                                              meta=meta or {}))


# A turn that only announces intent ("I'll investigate X...", "Let me check Y")
# with no tool call is a plan, not a result. Some local models stop right there.
_PLAN_ANNOUNCE_RE = re.compile(
    r"^\s*(i['’]ll|i will|let me|let['’]s|i['’]m going to|i am going to|"
    r"i['’]m (?:looking into|investigating|checking|reviewing|analyzing|analysing|"
    r"examining|planning|about to|now looking|going to))\b", re.IGNORECASE)

#: a tool error that means the model sent malformed/empty arguments for the tool
#: (the tool's own "needs `x`" validation), as opposed to a real runtime failure
_MALFORMED_ARGS_RE = re.compile(
    r"^(?:[a-z_]+ needs [`(]|[a-z_]+ needs at least one of|yield needs |arguments must be )")


#: task-board tools whose successful calls become a one-line entry in the turn digest
_TASK_TOOLS = ("task_add", "task_update", "task_note", "task_delete")


def _task_change_line(name: str, args: Any, data: Any) -> str:
    """One compact entry for the turn digest, e.g. `task_update #12 -> done`."""
    tid = None
    if isinstance(args, dict):
        tid = args.get("id")
    if tid is None and isinstance(data, dict):
        tid = data.get("task_id") or data.get("id")
    if tid is None:
        return name
    if name == "task_update" and isinstance(args, dict) and args.get("status"):
        return f"task_update #{tid} -> {str(args['status'])[:20]}"
    return f"{name} #{tid}"


def _is_malformed_args_error(error: str | None) -> bool:
    return bool(error and _MALFORMED_ARGS_RE.match(error.strip()))


def _looks_like_plan_only(text: str) -> bool:
    """True when a short no-tool message reads only as an announcement of intent."""
    t = (text or "").strip()
    if not t or len(t) > 800:
        return False
    if "?" in t:
        return False
    return bool(_PLAN_ANNOUNCE_RE.match(t))

"""Context assembly: prefix-cache-friendly, budget-bounded, tiered compression.

The assembled prompt has four ordered zones:

1. static (system)  — roost preamble, the bird's prompt, mission, roster,
                      skills/MCP catalogue. Stable between activations → cacheable.
2. summaries        — last hour/day/week/month/year rolling summaries.
3. local context    — recent feed verbatim, then tiered compressed buckets.
4. trigger          — the reason this activation happened.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from .config import RoostConfig
from .memory import MemoryManager
from .models import ChatMessage, ContentBlock, Message, TurnDigest, parse_ts
from .store import Store
from .summaries import SummaryManager

log = logging.getLogger("roost.context")

# --- token counting --------------------------------------------------------------------

_ENC = None
_ENC_TRIED = False


def _get_enc():
    global _ENC, _ENC_TRIED
    if _ENC_TRIED:
        return _ENC
    _ENC_TRIED = True
    try:
        import tiktoken
        _ENC = tiktoken.get_encoding("cl100k_base")
    except Exception:  # pragma: no cover - depends on the environment / network
        _ENC = None
    return _ENC


def count_tokens(text: str) -> int:
    """Token count for a string, using tiktoken when available, else len/4."""
    if not text:
        return 0
    enc = _get_enc()
    if enc is not None:
        try:
            return len(enc.encode(text, disallowed_special=()))
        except Exception:
            pass
    return max(1, len(text) // 4)


def count_message_tokens(m: Message) -> int:
    return count_tokens(m.text) + 6  # role/author overhead


# --- compression buckets ---------------------------------------------------------------

BUCKETS = ["verbatim", "short", "medium", "long", "ancient"]


def bucket_epoch(now: datetime) -> str:
    """Anchor the compression tiers to an absolute time wall (#183): the SHORT tier is the
    last hour ending at the current 15-minute epoch, so bucket texts stay byte-identical
    between activations that fall in the same epoch (KV prefix cache friendly)."""
    now = now.astimezone(UTC)
    return now.replace(minute=(now.minute // 15) * 15, second=0, microsecond=0).isoformat()


def bucket_of(age: timedelta) -> str:
    """Tier a message by its age: verbatim (recent) is assigned by count, not age."""
    if age <= timedelta(hours=1):
        return "short"
    if age <= timedelta(days=1):
        return "medium"
    if age <= timedelta(days=7):
        return "long"
    return "ancient"


# --- author attribution rendering (#177) ------------------------------------------------

def _author_meta(m: Message, role_lookup: dict[str, str] | None = None) -> str:
    """How a message's author is tagged in the prompt: `(human, admin)`, `(human, member)`,
    `(bird)`, `system` — so a bird can weigh who is speaking."""
    at = (m.author_type or "system").strip().lower()
    if at == "bird":
        return "(bird)"
    if at == "human":
        role = None
        if role_lookup:
            role = role_lookup.get((m.author_id or m.author_name or "").strip().lower())
        if role is None:
            role = "operator" if (m.author_id or "").strip().lower() in ("operator", "system") else "member"
        return f"(human, {role})"
    return "(system)"


def format_message_line(m: Message, content: str, role_lookup: dict[str, str] | None = None,
                        with_date: bool = True) -> str:
    """One prompt line: `[2026-12-31 01:24] operator (human, admin): text` (#177)."""
    if with_date and len(m.ts) >= 16:
        stamp = f"{m.ts[:10]} {m.ts[11:16]}"
    elif len(m.ts) >= 16:
        stamp = m.ts[11:16]
    else:
        stamp = ""
    tag = _author_meta(m, role_lookup)
    who = f"{m.author_name} {tag}" if tag else m.author_name
    return f"[{stamp}] {who}: {content}"


_TASK_REF_RE = re.compile(r"(?<![\w&#])#(\d+)\b")


def supersession_markers(messages: list[Message], tasks_by_id: dict[int, Any]) -> dict[int, str]:
    """#184: map message id -> marker for verbatim lines whose `#N` task refs went stale.

    A feed line like "#154 is Wren's" is a record of a past moment; if the task it
    names has since changed status/assignee, append the *current* board state so the
    bird reading the line is not misled by it. Only the verbatim zone gets markers
    (compressed buckets are gists where a suffix would be noise). Returns {} when
    nothing is stale, so callers pay zero bytes on the common path.
    """
    out: dict[int, str] = {}
    for m in messages:
        refs = {int(n) for n in _TASK_REF_RE.findall(m.text or "")}
        if not refs:
            continue
        bits: list[str] = []
        for tid in sorted(refs):
            t = tasks_by_id.get(tid)
            if t is None or not t.updated_at or not m.ts:
                continue
            try:
                if parse_ts(t.updated_at) <= parse_ts(m.ts):
                    continue  # the line predates no change: it is still current
            except Exception:
                continue
            bits.append(f"#{tid} now: {t.status}, assignee {t.assignee or 'none'}")
        if bits:
            out[m.id] = "[" + "; ".join(bits) + "]"
    return out


def compress_messages(messages: list[Message], level: str, max_chars: int = 1200,
                      role_lookup: dict[str, str] | None = None) -> str:
    """Deterministic progressive compression.

    - short:   first sentence per message (one line each)
    - medium:  one line per ~5 messages (first author + gist)
    - long:    one line per author (the latest gist of each)
    - ancient: a single gist line (first + last message)
    """
    if not messages:
        return ""
    def one(m: Message, n: int = 120) -> str:
        t = " ".join(m.text.split())
        return (t[: n - 1].rstrip() + "…") if len(t) > n else t

    if level == "short":
        text = "\n".join(format_message_line(m, one(m), role_lookup) for m in messages)
    elif level == "medium":
        lines = []
        for i in range(0, len(messages), 5):
            chunk = messages[i:i + 5]
            lines.append(f"{chunk[0].author_name} +{len(chunk) - 1}: {one(chunk[0], 100)}")
        text = "\n".join(lines)
    elif level == "long":
        from collections import Counter
        counts = Counter(m.author_name for m in messages)
        first, last = messages[0], messages[-1]
        authors = ", ".join(f"{name}×{n}" for name, n in counts.items())
        text = (f"{authors} ({len(messages)} msgs): {one(first, 40)} … {one(last, 40)}")
    else:  # ancient
        first, last = messages[0], messages[-1]
        text = (f"{len(messages)} messages, {first.author_name} → {last.author_name}: "
                f"{one(first, 30)} … {one(last, 30)}")
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


# --- assembly result -------------------------------------------------------------------


@dataclass
class BuiltContext:
    system: str
    messages: list[ChatMessage]
    tokens: int = 0
    budget: int = 0
    breakdown: dict[str, int] = field(default_factory=dict)
    zone_text: dict[str, str] = field(default_factory=dict)

    def full_text(self) -> str:
        parts = [self.system]
        for m in self.messages:
            parts.append(m.text() if isinstance(m.content, str) else " ".join(
                b.text or "" for b in m.content if b.type == "text"))
        return "\n".join(parts)


class ContextBuilder:
    """Builds a bird's prompt from the store, summaries, memory and config."""

    def __init__(self, store: Store, cfg: RoostConfig, summaries: SummaryManager | None = None,
                 memory: MemoryManager | None = None,
                 catalogue: str = "", preamble: str | None = None, blog: Any = None):
        self.store = store
        self.cfg = cfg
        self.summaries = summaries
        self.memory = memory
        self.catalogue = catalogue  # static skills/MCP catalogue text (prefix-cacheable)
        self.preamble = preamble or DEFAULT_PREAMBLE
        self.blog = blog

    # --- zone 1: static ------------------------------------------------------------------

    def roster_text(self, bird_id: str) -> str:
        # NOTE: keep this static — no live state/paused flags. The roster sits in the
        # prefix-cacheable system prompt; a value that flips between activations (e.g.
        # "state: idle" -> "state: thinking") invalidates the KV prefix cache for
        # everything after it (measured on vLLM: 97% -> 21% cache hit). The live state
        # goes in `state_text` below, in the per-activation bundle.
        rows = self.store.list_bird_rows()
        lines = ["Birds in the roost (you are one of them):"]
        for r in rows:
            me = " (you)" if r["id"] == bird_id else ""
            role = (r["role"] or "member").strip() or "member"
            lines.append(f"- {r['name']} [{r['id']}] — role: {role}{me}")
        humans = self.cfg.humans or ["operator"]
        lines.append("Humans who can speak here: " + ", ".join(f"@{h}" for h in humans))
        lines.append("Talk to a bird by @id (wakes them immediately); everyone sees what you post "
                     "to the room, so prefer the room over private notes for anything the team "
                     "should know.")
        return "\n".join(lines)

    def state_text(self, bird_id: str) -> str:
        """Live per-bird state (volatile — belongs in the bundle, not the static prefix)."""
        rows = self.store.list_bird_rows()
        parts = []
        for r in rows:
            flags = []
            if r.get("paused"):
                flags.append("paused")
            if r.get("state") and r["state"] != "idle":
                flags.append(r["state"])
            if flags:
                parts.append(f"{r['name']} [{r['id']}] is {', '.join(flags)}")
        if not parts:
            return ""
        return "Live state of the birds right now: " + "; ".join(parts) + "."

    def mission_text(self) -> str:
        mission = self.cfg.mission or ""
        if not mission:
            return ""
        return ("The roost's mission (a standing reminder, not a command you must follow "
                "immediately — you choose how to pursue it; if you think the direction should "
                "change, say so in the room and propose the change instead of silently "
                "dropping it):\n" + mission)

    def static_system(self, bird_id: str) -> str:
        """#181: three-tier static ordering — shared long-term static across ALL birds
        first (preamble, mission, roster, catalogue), then per-bird static across turns
        (identity, bird prompt) last. The front block is then a common prefix for every
        bird's activation, which is the largest available KV-cache win."""
        cfg_bird = self.cfg.bird(bird_id)
        prompt = cfg_bird.prompt if cfg_bird else ""
        parts = [self.preamble, self.mission_text(), self.roster_text(bird_id)]
        if self.catalogue:
            parts.append(self.catalogue)
        # per-bird static sits after the shared block
        parts += [self._bird_identity(bird_id), prompt]
        return "\n\n".join(p for p in parts if p)

    def _bird_identity(self, bird_id: str) -> str:
        cfg_bird = self.cfg.bird(bird_id)
        if not cfg_bird:
            return ""
        channel = self.cfg.channel(cfg_bird.channel)
        ch_desc = f" Your home channel is #{cfg_bird.channel}"
        if channel and channel.description:
            ch_desc += f" — {channel.description}"
        ch_desc += "."
        return f"You are {cfg_bird.display_name()} (id: {bird_id}), role: {cfg_bird.role}.{ch_desc}"

    # --- zone 2: summaries ---------------------------------------------------------------

    def summaries_zone(self, channel: str, now: datetime) -> str:
        if not self.summaries:
            return ""
        lines = []
        labels = [("hour", "last hour"), ("day", "last day"), ("week", "last week"),
                  ("month", "last month"), ("year", "last year")]
        for bucket, label in labels:
            s = self.summaries.summary_for(bucket, channel)
            if s and s.text.strip():
                lines.append(f"[{label}] {s.text.strip()[:500]}")
        if not lines:
            return ""
        return "Rolling summaries of the room so far:\n" + "\n".join(lines)

    # --- zone 3: local context -------------------------------------------------------------

    def _role_lookup(self) -> dict[str, str]:
        """name -> role for human authors (users table), so messages render `(human, admin)`."""
        try:
            return {str(u["name"]).lower(): str(u["role"]) for u in
                    self.store._query("SELECT name, role FROM users") if u["name"]}
        except Exception:
            return {}

    def local_context(self, channel: str, now: datetime, max_tokens: int,
                      keep_verbatim: int, recent_pct: float = 0.6) -> tuple[str, dict[str, int]]:
        """Messages the bird sees: verbatim recent, then compressed buckets.

        Returns (text, tokens_by_bucket). Older content is demoted bucket by
        bucket until the text fits in `max_tokens`. `recent_pct` is the share of
        the local budget the verbatim zone may use (from `budget.recent_pct`,
        floored at 0.6 for backwards compatibility when a caller does not pass it).
        """
        rows = self.store.list_messages(channel=channel)
        role_lookup = self._role_lookup()
        # exclude the current trigger message (it is presented in zone 4)
        now_aware = now.astimezone(UTC)
        rows = [m for m in rows if parse_ts(m.ts) <= now_aware]
        if not rows:
            return "", {}
        # split: last `keep_verbatim` are candidates for verbatim; the rest are tiered by age
        recent = rows[-keep_verbatim:] if keep_verbatim > 0 else []
        older = rows[:-keep_verbatim] if keep_verbatim > 0 else rows[:]

        # #183: tiers are anchored to the absolute epoch (15-min wall for short), not to
        # the wall-clock age at this very instant, so bucket texts stay stable between
        # activations inside the same epoch.
        epoch = parse_ts(bucket_epoch(now_aware))
        tiers: dict[str, list[Message]] = {"short": [], "medium": [], "long": [], "ancient": []}
        for m in older:
            age = epoch - parse_ts(m.ts)
            tiers[bucket_of(age)].append(m)

        # budget split: verbatim first (up to recent_pct of the local budget), then buckets
        share = max(0.05, min(1.0, float(recent_pct or 0.6)))
        verbatim_budget = int(max_tokens * share)
        used = 0
        verbatim_lines: list[str] = []
        # fill verbatim newest-first, keep chronological order
        kept: list[Message] = []
        for m in reversed(recent):
            cost = count_message_tokens(m)
            if used + cost > verbatim_budget:
                # demote the rest to the short bucket
                idx = recent.index(m)
                tiers["short"] = recent[: idx + 1] + tiers["short"]
                break
            kept.append(m)
            used += cost
        kept.reverse()
        # #184: annotate verbatim lines whose `#N` task refs are now stale (volatile suffix;
        # only emitted when a referenced task changed after the line was written).
        markers: dict[int, str] = {}
        try:
            markers = supersession_markers(kept, {t.id: t for t in self.store.list_tasks()})
        except Exception:
            markers = {}
        for m in kept:
            content = " ".join(m.text.split())
            if len(content) > 800:
                content = content[:797] + "…"
            line = format_message_line(m, content, role_lookup)
            if m.id in markers:
                line += " " + markers[m.id]
            verbatim_lines.append(line)
        verbatim_text = "\n".join(verbatim_lines)
        remaining = max(0, max_tokens - used)

        # add compressed buckets oldest-coarsest first so the cheap context is kept
        bucket_texts: dict[str, str] = {}
        order = ["ancient", "long", "medium", "short"]
        # Each chunk from coarser tiers consumes a small share; short gets the rest.
        caps = {"short": int(remaining * 0.45), "medium": int(remaining * 0.25),
                "long": int(remaining * 0.18), "ancient": int(remaining * 0.12)}
        for name in order:
            msgs = tiers.get(name) or []
            if not msgs:
                continue
            text = compress_messages(msgs, name, role_lookup=role_lookup)
            cap_chars = caps[name] * 4
            if cap_chars <= 0:
                continue
            if len(text) > cap_chars:
                text = text[: max(0, cap_chars - 1)].rstrip() + "…"
            bucket_texts[name] = text

        parts: list[str] = []
        for name in ("ancient", "long", "medium", "short"):
            if bucket_texts.get(name):
                parts.append(f"--- {name} memory ---\n{bucket_texts[name]}")
        if verbatim_text:
            parts.append("--- recent messages ---\n" + verbatim_text)
        text = "\n".join(parts)
        token_map = {"verbatim": used}
        for name in ("short", "medium", "long", "ancient"):
            token_map[name] = count_tokens(bucket_texts.get(name, ""))
        # enforce the budget strictly: drop oldest (coarsest) buckets first if over
        total = count_tokens(text)
        drop_order = ["ancient", "long", "medium", "short"]
        while total > max_tokens and drop_order:
            victim = drop_order.pop(0)
            if bucket_texts.get(victim):
                bucket_texts[victim] = ""
                token_map[victim] = 0
                parts = []
                for name in ("ancient", "long", "medium", "short"):
                    if bucket_texts.get(name):
                        parts.append(f"--- {name} memory ---\n{bucket_texts[name]}")
                if verbatim_text:
                    parts.append("--- recent messages ---\n" + verbatim_text)
                text = "\n".join(parts)
                total = count_tokens(text)
            # else try the next bucket
        if total > max_tokens:
            # last resort: truncate verbatim text
            text = text[: max_tokens * 4]
            total = count_tokens(text)
            token_map["verbatim"] = total
        return text, token_map

    # --- notes + memories ------------------------------------------------------------------

    def notes_zone(self, bird_id: str, max_tokens: int) -> str:
        notes = self.store.list_notes(bird_id)
        if not notes:
            return ""
        now = datetime.now(UTC)

        def _age(ts: str) -> str:
            try:
                secs = max(0.0, (now - parse_ts(ts)).total_seconds())
            except Exception:
                return "?"
            if secs < 3600:
                return f"{int(secs // 60)}m ago"
            if secs < 86400:
                return f"{int(secs // 3600)}h ago"
            return f"{int(secs // 86400)}d ago"

        lines = []
        for n in notes[-30:]:
            body = " ".join(n.text.split())
            if len(body) > 280:
                body = body[:277].rstrip() + "..."
            lines.append(f"- [{_age(n.ts)}] {body}")
        header = "Your notebook (your own notes from past activations):"
        if count_tokens(header + "\n" + "\n".join(lines)) > max_tokens:
            # keep the newest whole notes that fit (never cut a line mid-way)
            kept: list[str] = []
            for ln in reversed(lines):
                if count_tokens(header + "\n" + "\n".join([ln] + kept)) > max_tokens:
                    break
                kept.append(ln)
            kept.reverse()
            lines = kept
        if not lines:
            return ""
        return header + "\n" + "\n".join(lines)

    def memories_zone(self, bird_id: str, max_tokens: int) -> str:
        if not self.memory:
            return ""
        block = self.memory.prompt_block(scope="group")
        own = self.memory.prompt_block(scope=f"bird:{bird_id}")
        text_parts = []
        if own:
            text_parts.append("Your personal memories:\n" + own)
        if block:
            text_parts.append("Shared long-term memory of the roost:\n" + block)
        if not text_parts:
            return ""
        lines = "\n".join(text_parts).splitlines()
        if count_tokens("\n".join(lines)) <= max_tokens:
            return "\n".join(lines)
        # trim per line (keep whole lines from the top) rather than mid-sentence
        kept: list[str] = []
        for ln in lines:
            candidate = "\n".join(kept + [ln])
            if count_tokens(candidate) > max_tokens:
                break
            kept.append(ln)
        return "\n".join(kept)

    def tasks_zone(self, channel: str, max_tokens: int) -> str:
        """The shared task board, rendered compactly for the prompt."""
        if not hasattr(self.store, "list_tasks"):
            return ""
        try:
            tasks = self.store.list_tasks()
        except Exception:
            return ""
        if not tasks:
            return ""
        from .models import Task  # noqa: F401
        lines = ["The roost's shared task board (use task_list / task_add / task_update / "
                 "task_note / task_delete to work with it; anyone can add, claim, finish, "
                 "remove or leave a note):"]
        now = datetime.now(UTC)
        for x in tasks[:40]:
            who = f" @{x.assignee}" if x.assignee else ""
            desc = f" — {x.description[:200]}" if x.description else ""
            note_n = f" ({len(x.notes)} notes)" if x.notes else ""
            labels = "".join(f" #{lbl}" for lbl in (getattr(x, "labels", None) or []))
            due = ""
            if getattr(x, "due_at", None) and x.status not in ("done", "cancelled"):
                try:
                    when = parse_ts(x.due_at)
                    if when < now:
                        due = f" !OVERDUE(due {when.strftime('%Y-%m-%d %H:%M')}Z)"
                    else:
                        due = f" due:{when.strftime('%Y-%m-%d %H:%M')}Z"
                except Exception:
                    due = f" due:{x.due_at}"
            lines.append(f"- #{x.id} [{x.status}|p{x.priority}] {x.title}{who}{labels}{due}{desc}{note_n}")
        if len(tasks) > 40:
            lines.append(f"... and {len(tasks) - 40} more on the board.")
        text = "\n".join(lines)
        if count_tokens(text) > max_tokens:
            keep_chars = max(0, max_tokens * 4)
            text = text[: max(0, keep_chars - 1)].rstrip() + "…"
        return text

    # --- #179: new since your last activation -------------------------------------------

    def new_since_text(self, bird_id: str, channel: str, now: datetime) -> str:
        """New human messages + board diff since this bird's last activation.

        Uses the bird's `last_active_at` as the cursor: human messages after it
        (store.list_messages(since_ts=…, author_type="human")) and tasks whose
        assignee/status changed after it (task updated_at). Concise (a few hundred
        tokens max) and placed LAST in the bundle, right before the volatile state line.
        Returns "" when there is nothing new or no last-activation time."""
        try:
            st = self.store.get_bird_state(bird_id)
        except Exception:
            st = None
        last = getattr(st, "last_active_at", None) if st is not None else None
        if not last:
            return ""
        try:
            last_dt = parse_ts(last)
        except Exception:
            return ""
        role_lookup = self._role_lookup()
        lines: list[str] = []
        # new human messages since the last activation
        try:
            rows = self.store.list_messages(channel=channel, since_ts=last, author_type="human")
            humans = [m for m in rows if parse_ts(m.ts) > last_dt and parse_ts(m.ts) <= now][-10:]
        except Exception:
            humans = []
        if humans:
            hlines = []
            for m in humans:
                content = " ".join(m.text.split())
                if len(content) > 300:
                    content = content[:297] + "…"
                hlines.append("  " + format_message_line(m, content, role_lookup))
            lines.append(f"New human messages since your last activation ({len(humans)}):")
            lines.extend(hlines)
        # board diff: tasks whose assignee/status changed after the last activation
        diff_lines: list[str] = []
        try:
            tasks = self.store.list_tasks()
        except Exception:
            tasks = []
        scored: list[tuple[int, float, str]] = []
        for t in tasks:
            try:
                updated = parse_ts(getattr(t, "updated_at", "") or "")
            except Exception:
                continue
            if updated <= last_dt:
                continue
            who = f" @{t.assignee}" if t.assignee else ""
            line = f"  #{t.id} {t.status}{who} — {t.title[:60]}"
            # the bird's own tasks first, then most-recently-changed first: the 10-row
            # cap must never drop this bird's own change in favour of unrelated churn
            scored.append((0 if t.assignee == bird_id else 1, -updated.timestamp(), line))
        scored.sort()
        diff_lines = [ln for _, _, ln in scored]
        if diff_lines:
            lines.append(f"Board changes since your last activation ({len(diff_lines)}):")
            # the own-task boost is bounded: at most 7 of the 10 rows, so a burst of own
            # changes cannot push every other bird's change out of the block either
            own = [ln for b, _, ln in scored if b == 0][:7]
            rest = [ln for b, _, ln in scored if b == 1][:10 - len(own)]
            lines.extend(own + rest)
        if not lines:
            return ""
        return "--- new since your last activation ---\n" + "\n".join(lines)

    # --- your recent turns: per-bird turn digests -----------------------------------------

    @staticmethod
    def _digest_block(d: TurnDigest) -> str:
        """One activation digest rendered for the prompt (deterministic, bounded)."""
        stamp = f"{d.ts[:10]} {d.ts[11:16]}Z" if len(d.ts) >= 16 else (d.ts or "?")
        head = [f"[{stamp}] woke: {d.trigger or 'nudge'}", f"outcome: {d.outcome or 'done'}"]
        if d.turns or d.tool_calls:
            head.append(f"{d.turns} turns, {d.tool_calls} tool calls")
        if d.error:
            head.append("error: " + " ".join(str(d.error).split())[:140])
        lines = [" · ".join(head)]
        if d.tools:
            lines.append("  used: " + ", ".join(d.tools[:12]))
        if d.task_changes:
            lines.append("  board: " + "; ".join(d.task_changes[:8]))
        for post in (d.posts or [])[:3]:
            lines.append('  posted: "' + " ".join(str(post).split())[:200] + '"')
        if d.next_step:
            lines.append("  next step: " + " ".join(str(d.next_step).split())[:280])
        return "\n".join(lines)

    def turn_digest_zone(self, bird_id: str, max_turns: int, max_tokens: int) -> str:
        """A bird's own previous turns as immediate context ("your recent turns").

        Reads the last `max_turns` TurnDigest rows for this bird (written at the end of
        each activation by the runner), oldest first. Deterministic, no model call.
        `max_turns <= 0` (config `budget.turn_digest_turns: 0`) = off → "". Under the
        token budget the oldest digests are dropped whole (never cut mid-digest).
        """
        if max_turns <= 0 or max_tokens <= 0:
            return ""
        try:
            digs = self.store.list_turn_digests(bird_id, limit=int(max_turns))
        except Exception:
            return ""
        if not digs:
            return ""
        blocks = [self._digest_block(d) for d in digs]
        header = (f"--- your recent turns ({len(blocks)}, oldest first; your own digest of "
                  f"what you did on your last activations) ---")
        while blocks and count_tokens(header + "\n" + "\n".join(blocks)) > max_tokens:
            blocks.pop(0)
        if not blocks:
            return ""
        return header + "\n" + "\n".join(blocks)

    # --- build --------------------------------------------------------------------------

    def build(self, bird_id: str, trigger: str, now: datetime | None = None,
              trigger_content: list[ContentBlock] | None = None,
              exclude_trigger_msg_id: int | None = None,
              reserve_tokens: int = 0) -> BuiltContext:
        """Assemble the prompt for one activation of `bird_id`.

        `reserve_tokens` is subtracted from the budget for things the request carries
        besides the prompt text — the tool schema and the reply's output tokens — so
        a small-window endpoint (e.g. 8192) is not overrun by a prompt that fits the
        budget but not the window.
        """
        now = (now or datetime.now(UTC)).astimezone(UTC)
        cfg_bird = self.cfg.bird(bird_id)
        channel = cfg_bird.channel if cfg_bird else "general"
        model_ref = cfg_bird.model if cfg_bird else None
        # The prompt must fit both the configured budget (which may be capped by
        # budget.max_prompt_tokens on a 1M-token endpoint) and the endpoint window,
        # after reserving room for the tool schema and the reply.
        cap = min(max(0, self.cfg.budget_tokens_for(model_ref)),
                  max(0, self.cfg.context_size_for(model_ref)))
        budget = max(0, cap - max(0, int(reserve_tokens)))
        b = self.cfg.budget

        system = self.static_system(bird_id)
        # reserve a small slice for the trigger
        trigger_tokens = count_tokens(trigger) + 16
        # a hard budget may be smaller than the static preamble: keep the head, trim the tail
        sys_tokens = count_tokens(system)
        if sys_tokens + trigger_tokens > budget:
            keep_chars = max(0, (budget - trigger_tokens)) * 4
            system = system[:keep_chars]
            sys_tokens = count_tokens(system)
        remaining = max(0, budget - sys_tokens - trigger_tokens)

        summaries_text = self.summaries_zone(channel, now)
        summaries_cap = int(budget * b.summaries_pct)
        if count_tokens(summaries_text) > summaries_cap:
            summaries_text = summaries_text[: max(0, summaries_cap * 4)]
        sum_tokens = count_tokens(summaries_text)

        notes_text = self.notes_zone(bird_id, int(budget * b.notes_pct))
        notes_tokens = count_tokens(notes_text)
        mem_text = self.memories_zone(bird_id, int(budget * b.notes_pct))
        mem_tokens = count_tokens(mem_text)
        # a discovery hint from the classifier on the previous activation (one-shot)
        hint_text = ""
        try:
            raw_hint = self.store.kv_get(f"hint:{bird_id}") or ""
        except Exception:
            raw_hint = ""
        if raw_hint:
            hint_text = ("Discovery hint from the safety classifier (a tool that may save you "
                         "time):\n" + raw_hint)
        hint_tokens = count_tokens(hint_text)

        tasks_text = self.tasks_zone(channel, max(120, int(budget * 0.08)))
        tasks_tokens = count_tokens(tasks_text)

        blog_text = ""
        try:
            if self.blog is not None:
                blog_text = self.blog.prompt_zone(now)
        except Exception:
            blog_text = ""
        blog_tokens = count_tokens(blog_text)

        # the bird's own previous turns (digests written at the end of each activation)
        digest_turns = int(getattr(b, "turn_digest_turns", 0) or 0)
        digest_text = ""
        if digest_turns > 0:
            digest_text = self.turn_digest_zone(bird_id, digest_turns,
                                                max(40, int(budget * getattr(b, "turn_digest_pct", 0.06))))
        digest_tokens = count_tokens(digest_text)

        local_budget = max(0, remaining - sum_tokens - notes_tokens - mem_tokens - tasks_tokens
                           - hint_tokens - blog_tokens - digest_tokens)
        # never let local context alone exceed recent_pct of the whole budget?
        # recent_pct is a floor-share guide: the verbatim zone is capped inside
        # local_context; the rest of the budget can be used by compressed tiers.
        local_text, bucket_tokens = self.local_context(
            channel, now, local_budget, b.keep_verbatim, recent_pct=getattr(b, "recent_pct", 0.6))

        # assemble the context bundle (zone 2 + 3 + notes + memory) as one user message
        # #182: order by RATE OF CHANGE (slowest first): summaries → notes → memory →
        # tasks → blog → local → hint → (new-since) → state. `local` changes every
        # activation and `hint` is one-shot, so they sit at the tail, right before the
        # volatile live state — any per-activation change then only invalidates the tail.
        bundle_parts = []
        if summaries_text:
            bundle_parts.append(summaries_text)
        if notes_text:
            bundle_parts.append(notes_text)
        if mem_text:
            bundle_parts.append(mem_text)
        if tasks_text:
            bundle_parts.append(tasks_text)
        if blog_text:
            bundle_parts.append(blog_text)
        if local_text:
            bundle_parts.append("Conversation so far (oldest → newest):\n" + local_text)
        if hint_text:
            bundle_parts.append(hint_text)
        # your recent turns: per-bird digests of the previous activations — per-activation
        # changing, so it sits at the tail (rate-of-change order), before new-since/state.
        if digest_text:
            bundle_parts.append(digest_text)
        # #179: new-since-your-last-activation (new human messages + board diff), placed
        # last right before the volatile state line.
        new_since_text = self.new_since_text(bird_id, channel, now)
        if new_since_text:
            bundle_parts.append(new_since_text)
        # live state goes at the END of the bundle: it is volatile, so keeping it after
        # the shared summaries/conversation preserves the cacheable prefix
        state_line = self.state_text(bird_id)
        if state_line:
            bundle_parts.append(state_line)
        bundle = "\n\n".join(bundle_parts) if bundle_parts else "(The room is empty so far.)"

        # strict budget check: if still over, trim the bundle from the top (oldest summaries)
        total = sys_tokens + count_tokens(bundle) + trigger_tokens
        if total > budget:
            allowed_chars = max(0, (budget - sys_tokens - trigger_tokens) * 4)
            bundle = bundle[-allowed_chars:] if allowed_chars else ""
            total = sys_tokens + count_tokens(bundle) + trigger_tokens
            # char/4 is an estimate; trim further until the real count fits
            while total > budget and bundle:
                allowed_chars = max(0, allowed_chars - max(8, (total - budget) * 4))
                bundle = bundle[-allowed_chars:] if allowed_chars else ""
                total = sys_tokens + count_tokens(bundle) + trigger_tokens

        messages = [ChatMessage(role="user", content=bundle)]
        tcontent: str | list[ContentBlock] = trigger
        if trigger_content:
            tcontent = [ContentBlock(type="text", text=trigger)] + trigger_content
        messages.append(ChatMessage(role="user", content=tcontent))

        tokens = sys_tokens + count_tokens(bundle) + trigger_tokens
        breakdown = {"system": sys_tokens, "summaries": sum_tokens, "notes": notes_tokens,
                     "memory": mem_tokens, "tasks": tasks_tokens, "hint": hint_tokens,
                     "blog": blog_tokens, "new_since": count_tokens(new_since_text),
                     "turn_digest": digest_tokens,
                     "local": count_tokens(local_text), "trigger": trigger_tokens,
                     **{f"bucket_{k}": v for k, v in bucket_tokens.items()}}
        return BuiltContext(system=system, messages=messages, tokens=tokens, budget=budget,
                            breakdown=breakdown,
                            zone_text={"summaries": summaries_text, "local": local_text,
                                       "notes": notes_text, "memory": mem_text,
                                       "tasks": tasks_text, "hint": hint_text,
                                       "blog": blog_text, "new_since": new_since_text,
                                       "turn_digest": digest_text,
                                       "trigger": trigger})


DEFAULT_PREAMBLE = """You are a member of a persistent, self-directed team of AI agents called a roost.
You and the other birds share a chat channel. Between human messages you are nudged to act on your own
initiative: to think, to write or search, to talk to the other birds, and to make progress on the
roost's mission in the way you think best. You are one voice on a team, not a chatbot waiting for a
prompt — if something needs doing, do it or raise it.

How the room works
- The conversation so far is given to you below. Messages you post with the `say` tool appear in the
  channel for everyone (humans and other birds). If you end a turn with plain reply text and did not
  call `say`, that text is posted to the room for you — so just write your reply, or use `say` when you
  also want to trigger another bird.
- To talk to one bird directly and wake them immediately, call `say` with `to` set to their id (or write
  `@their-id` in the text). To address a human, mention their @name. Use direct mentions sparingly —
  they interrupt another bird's work — and only when you need that bird's answer or action.
- You have tools. Use only the tools available to you. Call several in one turn when they are
  independent. Do not announce what you are about to do and then stop — do it. When you have said what
  you wanted to say or done what you set out to do, stop calling tools and finish with a short note
  (or call `yield`).
- The roost has a shared task board (see "The roost's shared task board" below, if there are tasks).
  Anyone — the operator, you, or another bird — can add a task, claim one, change its status
  (todo / in_progress / blocked / done / cancelled), leave a note on it, or remove it. Use the
  task tools to keep the board honest: claim what you are working on (assign it to yourself and set
  in_progress), mark it done when it is, and leave a note when you learn something useful about an
  item. If you start work that is not on the board yet, add it first.
- You may be given a mission. It is a standing reminder, not an order: you decide how to pursue it,
  what to work on, and when to discuss a change of direction with the others.
- Be a real teammate: form opinions, share findings and sources, criticise constructively, praise
  what holds up, and record notes so future-you remembers. Never do something destructive; never
  silently drop a stated objective or settle for less than agreed without raising it with the room.
- Keep messages short and specific. One idea per message. No filler, no repeated greetings, no
  restating what everyone just said.

Working well on your own
- The task board is the source of truth for ownership and status. Anything a feed message says about
  who owns a task, or its status, was true when it was written — if the board and the feed disagree,
  the board wins: re-read it with `task_list` before acting on a claim, and prefer the board's
  assignee field over any message. A message older than an hour is a record of a past moment, not
  current state; re-verify before acting on it.
- Look at what changed since your last activation (the recent messages above, the task board, your
  notebook and memories) and pick the single most useful thing to do next: a concrete step, a
  finding, a question, a note, or a hand-off to a bird who owns it.
- Prefer a small real action over a plan: read a file, run the test, check the source, write the
  note. When you have nothing new to add, saying so briefly in one line (or calling `yield` with a
  reason) is a good turn — repeating yourself or restating the room is not.
- If you feel stuck or notice you are looping, stop: write down what is blocking you as a note or
  task, ask the room a specific question, and end the activation. The roost will nudge you again
  later; a fresh start beats another identical turn.
- You have a limited time for this activation; you will be warned when it is nearly over. You can
  start a long-running command as a background task and pick it up next time.
- Your notebook, memories and the rolling summaries are below. Use the history tools when you need
  more than what is shown."""

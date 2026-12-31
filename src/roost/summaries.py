"""Rolling summaries: hour/day/week/month/year buckets over the feed.

Summaries can be built deterministically (extractive, no model call) and optionally
polished by a model later. The extractive builder keeps the design testable and
cheap; a summariser callable can be plugged in to improve quality.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from .config import SummaryConfig
from .models import Message, Summary, iso, parse_ts, utcnow
from .store import Store

BUCKET_ORDER = ["hour", "day", "week", "month", "year"]

Summariser = Callable[[str, list[Message]], Awaitable[str]]

# #177: a model summariser must capture ATTRIBUTION of critical events — who asked or
# said it (the operator / a human member / a bird) — so later readers of the summary know
# whose word it was. The extractive fallback tags each line with the author's kind too.
SUMMARY_SYSTEM_PROMPT = """You summarise the conversation of a team of AI agents ("birds") and their
human operator. Write a short factual digest of what happened in the period.

Attribution is critical: for every important event, decision, request or claim, say WHO said
or asked for it — the operator (human, admin/operator), a human member, or a named bird — e.g.
"the operator asked for X", "wren (bird) reported Y", "a human member proposed Z". Do not
attribute something to the room collectively when a specific speaker is known. Keep the order
of events, keep it concise, and do not invent facts the messages do not contain."""


def bucket_start(ts: datetime, bucket: str) -> datetime:
    """Floor a timestamp to the start of its bucket period (UTC)."""
    ts = ts.astimezone(UTC)
    if bucket == "hour":
        return ts.replace(minute=0, second=0, microsecond=0)
    if bucket == "day":
        return ts.replace(hour=0, minute=0, second=0, microsecond=0)
    if bucket == "week":
        day = ts.replace(hour=0, minute=0, second=0, microsecond=0)
        return day - timedelta(days=day.weekday())
    if bucket == "month":
        return ts.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if bucket == "year":
        return ts.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    return ts


def bucket_end(start: datetime, bucket: str, seconds: dict[str, int]) -> datetime:
    """End of a bucket starting at `start`."""
    if bucket == "hour":
        return start + timedelta(hours=1)
    if bucket == "day":
        return start + timedelta(days=1)
    if bucket == "week":
        return start + timedelta(days=7)
    if bucket == "month":
        # calendar month
        y, m = start.year, start.month
        if m == 12:
            return start.replace(year=y + 1, month=1)
        return start.replace(month=m + 1)
    if bucket == "year":
        return start.replace(year=start.year + 1)
    return start + timedelta(seconds=seconds.get(bucket, 3600))


def extractive_summary(messages: list[Message], max_chars: int = 2000) -> str:
    """Deterministic extractive summary: one line per message, truncated to max_chars.

    Groups by author and time; picks the first sentence of long messages so a
    bucket of chat stays readable. Consecutive near-duplicate lines (>= 0.85
    word-trigram Jaccard, e.g. a bird repeating itself) are skipped, as are
    punctuation-only lines. On overflow the head (40%) and tail (60%) are kept
    because recent context matters more. Never empty when there are messages.
    """
    from .health import jaccard_trigrams

    if not messages:
        return ""
    lines: list[str] = []
    prev_text = ""
    for m in messages:
        text = " ".join(m.text.split())
        if not text or not any(ch.isalnum() for ch in text):
            continue
        # first sentence (up to . ! ?), fall back to the whole text
        first = text
        for sep in (". ", "! ", "? "):
            if sep in first:
                first = first.split(sep, 1)[0] + sep.strip()
                break
        if len(first) > 160:
            first = first[:157].rstrip() + "..."
        if prev_text and jaccard_trigrams(prev_text, first) >= 0.85:
            continue
        prev_text = first
        stamp = m.ts[11:16] if len(m.ts) >= 16 else ""
        tag = ""
        at = (m.author_type or "").lower()
        if at == "bird":
            tag = " (bird)"
        elif at == "human":
            tag = " (human)"
        lines.append(f"[{stamp}] {m.author_name}{tag}: {first}")
    if not lines:
        return ""
    out = "\n".join(lines)
    if len(out) > max_chars:
        # keep more of the tail (recent context matters more): 40% head, 60% tail
        head_n = int(max_chars * 0.4)
        tail_n = max_chars - head_n - 5
        out = out[:head_n].rstrip() + "\n...\n" + out[-tail_n:].lstrip()
    return out


class SummaryManager:
    """Builds and queries rolling summaries for a store."""

    def __init__(self, store: Store, cfg: SummaryConfig | None = None,
                 summariser: Summariser | None = None):
        self.store = store
        self.cfg = cfg or SummaryConfig()
        self.summariser = summariser  # optional async (channel, messages) -> text

    async def _summarise(self, channel: str, msgs: list[Message]) -> str:
        if self.summariser is not None:
            try:
                return await self.summariser(channel, msgs)
            except Exception:
                pass  # fall back to extractive
        return extractive_summary(msgs, self.cfg.max_chars)

    async def build_bucket(self, bucket: str, period_start: datetime, channel: str = "*",
                           messages: list[Message] | None = None) -> Summary:
        """Build (or rebuild) the summary for one bucket period."""
        seconds = self.cfg.buckets
        start_dt = bucket_start(period_start, bucket)
        end_dt = bucket_end(start_dt, bucket, seconds)
        start_s = iso(start_dt)
        end_s = iso(end_dt)
        if messages is None:
            rows = self.store.list_messages(channel=None if channel == "*" else channel,
                                            since_ts=start_s)
            messages = [m for m in rows if parse_ts(m.ts) < end_dt]
        text = await self._summarise(channel, messages)
        max_id = max((m.id or 0) for m in messages) if messages else 0
        s = Summary(bucket=bucket, period_start=start_s, period_end=end_s, channel=channel,
                    text=text, source_ids=f"[{max_id}]", created_at=utcnow())
        return self.store.upsert_summary(s)

    async def rebuild(self, channel: str = "*", now: datetime | None = None,
                      buckets: list[str] | None = None) -> list[Summary]:
        """Build the current-period summary plus the recent completed periods for each bucket."""
        now = (now or datetime.now(UTC)).astimezone(UTC)
        all_msgs = self.store.list_messages(channel=None if channel == "*" else channel)
        if not all_msgs:
            return []
        results: list[Summary] = []
        for bucket in (buckets or list(self.cfg.buckets.keys())):
            if bucket not in self.cfg.buckets:
                continue
            # current period
            cur_start = bucket_start(now, bucket)
            cur = [m for m in all_msgs if parse_ts(m.ts) >= cur_start]
            if cur:
                results.append(await self.build_bucket(bucket, cur_start, channel, cur))
            # previous period
            prev_end = cur_start
            prev_start = bucket_start(cur_start - timedelta(seconds=1), bucket)
            prev = [m for m in all_msgs if prev_start <= parse_ts(m.ts) < prev_end]
            if prev:
                results.append(await self.build_bucket(bucket, prev_start, channel, prev))
        return results

    async def incremental(self, now: datetime | None = None) -> list[Summary]:
        """Produce summaries for the current buckets of every channel from recent messages."""
        now = (now or datetime.now(UTC)).astimezone(UTC)
        channels = {m.channel for m in self.store.list_messages()}
        out: list[Summary] = []
        for ch in channels:
            out.extend(await self.rebuild(channel=ch, now=now))
        out.extend(await self.rebuild(channel="*", now=now))
        return out

    def summary_for(self, bucket: str, channel: str | None = None) -> Summary | None:
        """Most recent summary for a bucket (optionally per channel)."""
        return self.store.get_summary(bucket, channel=channel)

    def summaries_since(self, since_iso: str, channel: str | None = None,
                        buckets: list[str] | None = None) -> list[Summary]:
        """All summaries whose period ends at/after `since_iso`."""
        want = set(buckets) if buckets else None
        return [s for s in self.store.list_summaries(channel=channel, since=since_iso)
                if (want is None or s.bucket in want)]

    def period_summary(self, start_iso: str, end_iso: str, channel: str | None = None) -> dict[str, Any]:
        """Return the best available summaries and the raw messages in a period."""
        end_dt = parse_ts(end_iso)
        start_dt = parse_ts(start_iso)
        msgs = [m for m in self.store.list_messages(channel=channel, since_ts=start_iso)
                if parse_ts(m.ts) <= end_dt]
        sums = [s for s in self.store.list_summaries(channel=channel, since=start_iso)
                if parse_ts(s.period_start) <= end_dt and parse_ts(s.period_end) >= start_dt]
        return {

            "messages": msgs,
            "summaries": sums,
            "period_start": start_iso,
            "period_end": end_iso,
        }


def parse_period(period: str, now: datetime | None = None) -> tuple[str, str]:
    """Turn a period name (`1h`, `1d`, `7d`, `1w`, `1mo`, `1y`, or `hour`/`day`/...) into
    (start_iso, end_iso)."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    aliases = {
        "hour": timedelta(hours=1), "1h": timedelta(hours=1), "h": timedelta(hours=1),
        "day": timedelta(days=1), "1d": timedelta(days=1), "24h": timedelta(days=1),
        "week": timedelta(days=7), "1w": timedelta(days=7), "7d": timedelta(days=7),
        "month": timedelta(days=30), "1mo": timedelta(days=30), "30d": timedelta(days=30),
        "year": timedelta(days=365), "1y": timedelta(days=365), "365d": timedelta(days=365),
    }
    key = period.strip().lower()
    if key in aliases:
        delta = aliases[key]
    elif key.endswith("h") and key[:-1].isdigit():
        delta = timedelta(hours=int(key[:-1]))
    elif key.endswith("d") and key[:-1].isdigit():
        delta = timedelta(days=int(key[:-1]))
    elif key.endswith("w") and key[:-1].isdigit():
        delta = timedelta(weeks=int(key[:-1]))
    else:
        delta = timedelta(hours=1)
    start = now - delta
    return (iso(start), iso(now))

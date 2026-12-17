"""Shifts: rotating sets of birds so only one model set is active at a time.

A home-inference friendly arrangement: each *shift* is a named set of birds.
When shifts are enabled only the birds in the **active shift** are nudged by the
scheduler; inputs (mentions, triggers, human messages addressed to them) for a
bird that is not on shift are **queued** and delivered when its shift starts.

Policies (`ShiftsConfig.policy`):

- `rotate`       — fixed-length rotation through the shifts in order.
- `vote`         — the active shift votes (via the `shift_vote` tool) on which shift
                   goes next. A vote closes after `vote_window_seconds`, when the
                   active shift has all voted, or when `vote_critical_mass` birds
                   have called `shift_vote`. A shift that won by its own votes
                   ("self-elected") cannot be self-elected twice in a row.
- `election`     — every bird votes on its own model, without communication, over a
                   long span (`election_span_seconds`), with sequential model
                   loading: the caller (`Roost.run_election`) triggers birds one at
                   a time (one model at a time) with reason `election`, they call
                   `shift_vote`, then the winner takes the next shift.
- `scheduled`    — each shift may carry `length_seconds` and the rotation is by
                   wall-clock blocks.

State lives in the store's `kv` table (`shift:active`, `shift:changed_at`,
`shift:vote` JSON, `shift:self_elected`) and the queue in `shift_queue`.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from .config import ShiftConfig, ShiftsConfig
from .models import utcnow
from .store import Store

log = logging.getLogger("roost.shifts")


@dataclass
class VoteState:
    open: bool = False
    started_at: str | None = None
    closes_at: str | None = None
    # bird_id -> candidate shift id
    votes: dict[str, str] = field(default_factory=dict)
    # birds that have called shift_vote (for critical mass)
    callers: list[str] = field(default_factory=list)
    reason: str = ""  # "end_of_block" | "critical_mass" | "command"

    def to_dict(self) -> dict[str, Any]:
        return {"open": self.open, "started_at": self.started_at, "closes_at": self.closes_at,
                "votes": self.votes, "callers": self.callers, "reason": self.reason}

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> VoteState:
        if not d:
            return cls()
        return cls(open=bool(d.get("open")), started_at=d.get("started_at"),
                   closes_at=d.get("closes_at"), votes=dict(d.get("votes") or {}),
                   callers=list(d.get("callers") or []), reason=d.get("reason", ""))


class ShiftManager:
    """Owns shift state: active shift, rotation, voting, election tallies and the queue."""

    def __init__(self, store: Store, cfg: ShiftsConfig, channel_cfg: Any = None):
        self.store = store
        self.cfg = cfg
        self._ensure_tables()
        self._active: str | None = self.store.kv_get("shift:active")
        self._changed_at: str | None = self.store.kv_get("shift:changed_at")
        # a freshly-enabled roost starts on the first shift
        if self.cfg.enabled and self.cfg.shifts and not self._active:
            self._activate(self.cfg.shifts[0].id, now=datetime.now(UTC))

    def _ensure_tables(self) -> None:
        with self.store._lock:
            self.store._conn.executescript("""
            CREATE TABLE IF NOT EXISTS shift_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                bird_id TEXT NOT NULL,
                channel TEXT NOT NULL DEFAULT 'general',
                text TEXT NOT NULL DEFAULT '',
                content_json TEXT,
                mentions TEXT,
                reason TEXT NOT NULL DEFAULT 'mentioned',
                source TEXT,
                source_name TEXT,
                created_at TEXT NOT NULL,
                delivered_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_shift_queue_bird ON shift_queue(bird_id, delivered_at);
            """)
            self.store._conn.commit()

    # --- basics -------------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.enabled and self.cfg.shifts)

    def shift(self, sid: str) -> ShiftConfig | None:
        return self.cfg.shift(sid)

    def active_id(self) -> str | None:
        if not self.enabled:
            return None
        return self._active or (self.cfg.shifts[0].id if self.cfg.shifts else None)

    def active_shift(self) -> ShiftConfig | None:
        sid = self.active_id()
        return self.shift(sid) if sid else None

    def is_active_bird(self, bird_id: str) -> bool:
        """True when the bird may act now (shifts disabled -> everyone is active)."""
        if not self.enabled:
            return True
        sh = self.active_shift()
        return sh is not None and bird_id in sh.birds

    def shift_length(self, sh: ShiftConfig) -> float:
        if sh.length_seconds and sh.length_seconds > 0:
            return float(sh.length_seconds)
        return float(self.cfg.rotate_seconds)

    def scheduled_shift_at(self, now: datetime | None = None) -> str | None:
        """The shift whose time-of-day window contains `now` (policy `scheduled`).

        Shifts with `start_hour` set are ordered by their hour; the window of each runs
        from its hour to the next one's (wrapping past midnight). Shifts without an hour
        are ignored. A tz offset can be given per-shift as `utc_offset_hours`.
        """
        timed = [(s.start_hour, s) for s in self.cfg.shifts
                 if s.start_hour is not None and 0 <= int(s.start_hour) <= 23]
        if not timed:
            return None
        timed.sort(key=lambda t: t[0])
        now = (now or datetime.now(UTC)).astimezone(UTC)
        ids = [x for _, x in timed]
        cur = now.hour * 60 + now.minute + now.second / 60.0
        for i, (_, s) in enumerate(timed):
            s_off = float(s.utc_offset_hours or 0.0)
            start_min = (int(s.start_hour) * 60 - s_off * 60) % (24 * 60)
            nxt = ids[(i + 1) % len(ids)]
            n_off = float(nxt.utc_offset_hours or 0.0)
            end_min = (int(nxt.start_hour) * 60 - n_off * 60) % (24 * 60)
            span = (end_min - start_min) % (24 * 60) or 24 * 60
            since = (cur - start_min) % (24 * 60)
            if since < span:
                return s.id
        return None

    def _scheduled_seconds_left(self, now: datetime) -> float | None:
        """Seconds until the scheduled window of the active shift ends (or None)."""
        timed = [(s.start_hour, s) for s in self.cfg.shifts
                 if s.start_hour is not None and 0 <= int(s.start_hour) <= 23]
        if not timed:
            return None
        timed.sort(key=lambda t: t[0])
        sh = self.active_shift()
        if sh is None or sh.start_hour is None:
            return None
        ids = [x for _, x in timed]
        if sh not in ids:
            return None
        idx = ids.index(sh)
        nxt = ids[(idx + 1) % len(ids)]
        off = float(sh.utc_offset_hours or 0.0)
        nxt_off = float(nxt.utc_offset_hours or 0.0)
        start_min = (int(sh.start_hour) * 60 - off * 60) % (24 * 60)
        end_min = (int(nxt.start_hour) * 60 - nxt_off * 60) % (24 * 60)
        span_min = (end_min - start_min) % (24 * 60) or 24 * 60
        now_utc = now.astimezone(UTC)
        cur = now_utc.hour * 60 + now_utc.minute + now_utc.second / 60.0 + now_utc.microsecond / 6e7
        since = (cur - start_min) % (24 * 60)
        return max(0.0, span_min * 60 - since * 60)

    def time_to_next_shift(self, now: datetime | None = None) -> float | None:
        """Seconds until the next shift change (None when shifts are disabled)."""
        if not self.enabled:
            return None
        now = now or datetime.now(UTC)
        if (self.cfg.policy or "").lower() == "scheduled":
            sched = self._scheduled_seconds_left(now)
            if sched is not None:
                return sched
        sh = self.active_shift()
        if sh is None:
            return None
        changed = self._changed_at or self.store.kv_get("shift:changed_at")
        try:
            from .models import parse_ts
            started = parse_ts(changed) if changed else now
        except Exception:
            started = now
        length = self.shift_length(sh)
        elapsed = max(0.0, (now - started).total_seconds())
        remaining = length - elapsed
        if remaining <= 0 and self.cfg.policy == "rotate":
            return 0.0
        return max(0.0, remaining)

    def _activate(self, sid: str, now: datetime | None = None, *, self_elected: bool = False,
                  reason: str = "rotate") -> None:
        now = now or datetime.now(UTC)
        self._active = sid
        self._changed_at = now.isoformat().replace("+00:00", "Z")
        self.store.kv_set("shift:active", sid)
        self.store.kv_set("shift:changed_at", self._changed_at)
        self.store.kv_set("shift:changed_reason", reason)
        self.store.kv_set("shift:self_elected", "1" if self_elected else "0")
        self.store.add_event("shift_changed", None, shift=sid, reason=reason,
                             self_elected=self_elected)

    # --- rotation ----------------------------------------------------------------------

    def _order(self) -> list[ShiftConfig]:
        return list(self.cfg.shifts)

    def next_shift_id(self, current: str | None = None) -> str | None:
        """The shift after `current` in rotation order (wraps)."""
        order = self._order()
        if not order:
            return None
        cur = current or self.active_id()
        ids = [s.id for s in order]
        if cur not in ids:
            return ids[0]
        return ids[(ids.index(cur) + 1) % len(ids)]

    def rotate(self, now: datetime | None = None) -> str | None:
        """Advance to the next shift in rotation order. Returns the new shift id."""
        nxt = self.next_shift_id()
        if nxt is None:
            return None
        was_self = self.store.kv_get("shift:self_elected") == "1"
        # rotating away resets self-election: the new shift hasn't self-elected yet
        self._activate(nxt, now=now, self_elected=False, reason="rotate")
        _ = was_self
        return nxt

    def maybe_rotate(self, now: datetime | None = None) -> str | None:
        """Called by the scheduler: rotate / open a vote / start an election when due.

        Returns the new active shift id if one was activated, else None.
        """
        if not self.enabled:
            return None
        now = now or datetime.now(UTC)
        policy = (self.cfg.policy or "rotate").lower()
        remaining = self.time_to_next_shift(now)
        if policy == "scheduled":
            # time-of-day: activate the shift whose window contains `now` when it differs
            target = self.scheduled_shift_at(now)
            if target and target != self.active_id():
                self._activate(target, now=now, self_elected=False, reason="scheduled")
                return target
            # when no shift declares an hour, fall back to fixed-length rotation
            if target is None and remaining is not None and remaining <= 0:
                return self.rotate(now)
            return None
        if policy == "rotate":
            if remaining is not None and remaining <= 0:
                return self.rotate(now)
            return None
        if policy == "vote":
            vs = self.vote_state()
            if vs.open:
                # close the vote when the window expires or everyone on shift voted
                closes = vs.closes_at
                if closes:
                    from .models import parse_ts
                    if now >= parse_ts(closes):
                        return self.close_vote(now)
                active = self.active_shift()
                if active and all(b in vs.votes for b in active.birds):
                    return self.close_vote(now)
                return None
            # not voting: open one at the end of the block
            if remaining is not None and remaining <= 0:
                self.start_vote("end_of_block", now=now)
                return None
            return None
        if policy == "election":
            # the scheduler drives elections (see Scheduler.tick / election_due); here we
            # only flip to the next shift by rotation as a fallback if nobody ran one, so
            # an election that fails does not stall the roost.
            if remaining is not None and remaining <= 0 and not self.vote_state().open:
                return self.rotate(now)
            return None
        return None

    def election_due(self, now: datetime | None = None) -> bool:
        """True when policy is `election`, the block expired and no election is running."""
        if not self.enabled:
            return False
        if (self.cfg.policy or "").lower() != "election":
            return False
        if self.vote_state().open:
            return False
        remaining = self.time_to_next_shift(now)
        return remaining is not None and remaining <= 0

    # --- voting -------------------------------------------------------------------------

    def vote_state(self) -> VoteState:
        raw = self.store.kv_get("shift:vote")
        if not raw:
            return VoteState()
        try:
            return VoteState.from_dict(json.loads(raw))
        except Exception:
            return VoteState()

    def _save_vote(self, vs: VoteState) -> None:
        self.store.kv_set("shift:vote", json.dumps(vs.to_dict()))

    def start_vote(self, reason: str = "end_of_block", now: datetime | None = None) -> VoteState:
        """Open a vote on which shift goes next (closes after vote_window_seconds)."""
        now = now or datetime.now(UTC)
        if not self.enabled:
            return VoteState()
        vs = self.vote_state()
        if vs.open:
            return vs
        closes = now + timedelta(seconds=float(self.cfg.vote_window_seconds))
        vs = VoteState(open=True, started_at=now.isoformat().replace("+00:00", "Z"),
                       closes_at=closes.isoformat().replace("+00:00", "Z"), votes={}, callers=[],
                       reason=reason)
        self._save_vote(vs)
        self.store.add_event("shift_vote_open", None, reason=reason, closes_at=vs.closes_at)
        return vs

    def cast_vote(self, bird_id: str, target: str | None = None,
                  now: datetime | None = None) -> dict[str, Any]:
        """A bird votes for `target` (default: its own shift). Opens a vote on a critical mass."""
        now = now or datetime.now(UTC)
        if not self.enabled:
            return {"ok": False, "error": "shifts are not enabled"}
        sh = self.shift(target) if target else None
        if target and sh is None:
            return {"ok": False, "error": f"unknown shift {target!r}; shifts: "
                                          + ", ".join(s.id for s in self.cfg.shifts)}
        # the shift the bird belongs to (its "own" option when it does not name one)
        own = None
        for s in self.cfg.shifts:
            if bird_id in s.birds:
                own = s.id
                break
        target_id = target or own
        if target_id is None:
            return {"ok": False, "error": f"{bird_id} is not in any shift"}
        vs = self.vote_state()
        if not vs.open:
            # a call to shift_vote can trigger a vote once a critical mass has done so
            vs = self.start_vote("critical_mass", now=now)
        if bird_id in vs.callers:
            return {"ok": False, "error": f"{bird_id} has already voted in this round"}
        vs.callers.append(bird_id)
        vs.votes[bird_id] = target_id
        self._save_vote(vs)
        self.store.add_event("shift_vote", bird_id, vote=target_id, round_reason=vs.reason)
        # critical mass: enough distinct callers -> close early
        result: dict[str, Any] = {"ok": True, "vote": target_id, "tally": self.tally(vs),
                                  "open": True}
        if (vs.reason not in ("end_of_block", "election")
                and len(vs.callers) >= int(self.cfg.vote_critical_mass)):
            closed = self.close_vote(now)
            result["closed"] = True
            result["winner"] = closed
        return result

    def tally(self, vs: VoteState | None = None) -> dict[str, int]:
        vs = vs or self.vote_state()
        out: dict[str, int] = {}
        for target in vs.votes.values():
            out[target] = out.get(target, 0) + 1
        return out

    def close_vote(self, now: datetime | None = None) -> str | None:
        """Pick the winner and activate it. Self-election is allowed once in a row."""
        now = now or datetime.now(UTC)
        vs = self.vote_state()
        if not vs.open:
            return None
        counts = self.tally(vs)
        vs.open = False
        if not counts:
            # nobody voted: fall back to rotation order
            nxt = self.next_shift_id()
            self._save_vote(vs)
            if nxt:
                self._activate(nxt, now=now, reason="vote_no_votes")
            return nxt
        # a shift that is currently active and won by its own members' votes is "self-elected"
        current = self.active_id()
        self_votes = sum(1 for b, t in vs.votes.items() if t == current and current in
                         (self._shift_of(b) or ()))
        self_elected_now = bool(current and current in counts and self_votes == counts[current]
                                and self_votes > 0)
        previous_self = self.store.kv_get("shift:self_elected") == "1"
        if self_elected_now and previous_self and len(counts) > 0:
            # it already elected itself once in a row: drop its votes and pick the next best
            self.store.add_event("shift_self_election_blocked", None, shift=current)
            counts.pop(current, None)
        if not counts:
            winner = self.next_shift_id()
            self._save_vote(vs)
            if winner:
                self._activate(winner, now=now, self_elected=False, reason="vote_fallback")
            return winner
        # highest count wins; tie -> rotation order starting after the current shift
        order = [s.id for s in self.cfg.shifts]
        cur_idx = order.index(current) if current in order else -1
        def rank(sid: str) -> tuple[int, int]:
            dist = (order.index(sid) - cur_idx) % max(1, len(order)) if sid in order else 999
            return (-counts[sid], dist)
        winner = sorted(counts, key=rank)[0]
        self_elected = bool(winner == current and self_elected_now)
        self._save_vote(vs)
        self._activate(winner, now=now, self_elected=self_elected, reason="vote")
        return winner

    def _shift_of(self, bird_id: str) -> tuple[str, ...]:
        for s in self.cfg.shifts:
            if bird_id in s.birds:
                return (s.id,)
        return ()

    # --- election (sequential, on each bird's own model) --------------------------------

    def election_plan(self) -> list[str]:
        """The order birds vote in an election: shift by shift, so models load one set at a time."""
        out: list[str] = []
        for s in self.cfg.shifts:
            for b in s.birds:
                if b not in out:
                    out.append(b)
        return out

    # --- queue for birds not on shift ---------------------------------------------------

    def enqueue(self, bird_id: str, channel: str, text: str = "", *, content: list | None = None,
                mentions: list[str] | None = None, reason: str = "mentioned",
                source: str | None = None, source_name: str | None = None) -> int:
        cur = self.store._exec(
            "INSERT INTO shift_queue(bird_id,channel,text,content_json,mentions,reason,source,"
            "source_name,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (bird_id, channel, text,
             json.dumps([c.to_dict() for c in content]) if content else None,
             json.dumps(mentions) if mentions else None, reason, source, source_name, utcnow()),
        )
        return cur.lastrowid or 0

    def pending(self, bird_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM shift_queue WHERE delivered_at IS NULL"
        params: list[Any] = []
        if bird_id:
            sql += " AND bird_id=?"
            params.append(bird_id)
        sql += " ORDER BY id ASC"
        return [dict(r) for r in self.store._query(sql, params)]

    def take_pending(self, bird_id: str) -> list[dict[str, Any]]:
        """Return and mark delivered the queued inputs for `bird_id`."""
        rows = self.pending(bird_id)
        if rows:
            now = utcnow()
            for r in rows:
                self.store._exec("UPDATE shift_queue SET delivered_at=? WHERE id=?", (now, r["id"]))
        return rows

    def purge_queue(self, older_than_iso: str) -> int:
        cur = self.store._exec("DELETE FROM shift_queue WHERE delivered_at IS NOT NULL AND delivered_at<?",
                               (older_than_iso,))
        return cur.rowcount or 0

    # --- prompt / status ----------------------------------------------------------------

    def describe(self, now: datetime | None = None, bird_id: str | None = None) -> str:
        """A compact line for prompts/status: active shift, members, time to next shift.

        With `bird_id` it also says whether that bird is on shift and, if not, that its
        inputs are queued until its shift starts."""
        if not self.enabled:
            return ""
        now = now or datetime.now(UTC)
        sh = self.active_shift()
        if sh is None:
            return ""
        rem = self.time_to_next_shift(now)
        mins = int(rem // 60) if rem is not None else 0
        secs = int(rem % 60) if rem is not None else 0
        nxt = self.next_shift_id()
        parts = [f"Current shift: {sh.display_name()} (`{sh.id}`) — birds: {', '.join(sh.birds) or 'none'}"]
        if sh.description:
            parts.append(sh.description)
        you = bird_id
        if you:
            on = "you are on shift" if self.is_active_bird(you) else "you are off shift"
            parts.append(on)
        if rem is not None:
            parts.append(f"next shift in {mins}m{secs:02d}s" + (f" ({nxt})" if nxt else ""))
            if you and not self.is_active_bird(you):
                parts.append("inputs for off-shift birds are queued and delivered when their shift starts")
        parts.append(f"policy: {self.cfg.policy}")
        return "; ".join(parts) + "."

    def status(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        vs = self.vote_state()
        return {"enabled": self.enabled, "policy": self.cfg.policy,
                "active": self.active_id(), "changed_at": self._changed_at,
                "time_to_next_shift": self.time_to_next_shift(now),
                "shifts": [{"id": s.id, "name": s.display_name(), "birds": s.birds,
                            "length_seconds": self.shift_length(s),
                            "description": s.description} for s in self.cfg.shifts],
                "vote": vs.to_dict(), "tally": self.tally(vs) if vs.open else {},
                "queued": len(self.pending())}

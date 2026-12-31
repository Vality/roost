"""Scheduler: decides *which* bird to nudge *when*, under the configured run mode.

Modes:
- timer         each bird is nudged at its own interval (config `nudge.interval` or default)
- fast          nudge as quickly as possible, respecting a floor (min_interval_seconds)
- alternating   one bird at a time, round-robin, each gets a turn then the next
- time_blocked  birds take turns in fixed time blocks (run.turn_seconds each)
- concurrent    every due bird is activated concurrently (bounded by concurrent_max)

Pause gates: `paused_all` or a bird's own `paused` flag. A bird in cooldown is skipped
until its cooldown expires.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import Any

from .models import parse_ts

log = logging.getLogger("roost.scheduler")


class Scheduler:
    def __init__(self, roost: Any):
        self.roost = roost
        self.cfg = roost.cfg
        self.running = False
        self._task: asyncio.Task | None = None
        self._last_nudge: dict[str, float] = {}
        self._rr_index = 0
        self._block_started = 0.0
        self._block_owner: str | None = None
        self._started_at = 0.0
        self._in_flight: set[asyncio.Task] = set()
        self._nudges = 0
        self._stop_event: asyncio.Event | None = None
        self._election_running = False
        self._last_delivered_shift: str | None = None

    # --- timing helpers ---------------------------------------------------------------

    def interval_for(self, bird_id: str) -> float:
        b = self.cfg.bird(bird_id)
        d = b.nudge if b else {}
        if d.get("interval") is not None:
            try:
                return max(self.cfg.run.min_interval_seconds, float(d["interval"]))
            except (TypeError, ValueError):
                pass
        return max(self.cfg.run.min_interval_seconds, float(self.cfg.run.default_interval_seconds))

    def _now(self) -> float:
        return time.monotonic()

    def _eligible(self, bird_id: str) -> tuple[bool, str]:
        row = self.roost.store.get_bird_row(bird_id)
        if not row:
            return False, "unknown"
        if not row["enabled"]:
            return False, "disabled"
        if row["paused"]:
            return False, "paused"
        if self.roost.is_paused_all():
            return False, "all paused"
        # cooldown check
        cd = self.roost.store.kv_get(f"cooldown:{bird_id}")
        if cd:
            try:
                if parse_ts(cd) > datetime.now(UTC):
                    return False, "cooldown"
            except Exception:
                pass
        # shifts: only the active shift's birds may be nudged
        if self.roost.shifts.enabled and not self.roost.shifts.is_active_bird(bird_id):
            return False, "off shift"
        # a bird whose activation is still running must not be picked again: it would
        # only be skipped, and in the rotating modes it would block the next bird
        # (v0.6.0 — e.g. alternating/time_blocked with one slow bird).
        runner = getattr(self.roost, "runner", None)
        if runner is not None and bird_id in runner._locks and runner._locks[bird_id].locked():
            return False, "busy"
        return True, "ok"

    def due(self, now: float | None = None) -> list[str]:
        """Birds due for a nudge under the current mode (excluding ones already running)."""
        now = now or self._now()
        ids = [r["id"] for r in self.roost.store.list_bird_rows()]
        eligible = [b for b in ids if self._eligible(b)[0]]
        mode = self.roost.mode
        if mode == "fast":
            floor = float(self.cfg.run.min_interval_seconds)
            return [b for b in eligible if now - self._last_nudge.get(b, 0) >= floor]
        if mode == "timer":
            return [b for b in eligible if now - self._last_nudge.get(b, 0) >= self.interval_for(b)]
        if mode == "concurrent":
            return [b for b in eligible if now - self._last_nudge.get(b, 0) >= self.interval_for(b)]
        if mode == "alternating":
            if not eligible:
                return []
            # one bird at a time, round-robin
            for _ in range(len(eligible)):
                pick = eligible[self._rr_index % len(eligible)]
                self._rr_index += 1
                if now - self._last_nudge.get(pick, 0) >= self.cfg.run.min_interval_seconds:
                    return [pick]
            return []
        if mode == "time_blocked":
            if not eligible:
                return []
            block = float(self.cfg.run.turn_seconds)
            if self._block_owner is None or now - self._block_started >= block or \
                    self._block_owner not in eligible:
                # next bird's block
                if self._block_owner in eligible:
                    self._rr_index += 1
                self._block_owner = eligible[self._rr_index % len(eligible)]
                self._block_started = now
            # nudged at the start of its block and then at most once per interval within it
            owner = self._block_owner
            last = self._last_nudge.get(owner, 0.0)
            if last < self._block_started or now - last >= self.interval_for(owner):
                return [owner]
            return []
        # unknown mode -> timer behaviour
        return [b for b in eligible if now - self._last_nudge.get(b, 0) >= self.interval_for(b)]

    def next_due_in(self, now: float | None = None) -> float | None:
        """Seconds until the earliest eligible bird becomes due under the current mode.

        A QOL read-out for `roost status` / the status page; does not mutate rotation."""
        now = self._now() if now is None else now
        rows = [r["id"] for r in self.roost.store.list_bird_rows()]
        eligible = [b for b in rows if self._eligible(b)[0]]
        if not eligible:
            return None
        mode = self.roost.mode
        waits: list[float] = []
        floor = float(self.cfg.run.min_interval_seconds)
        for b in eligible:
            last = self._last_nudge.get(b, 0.0)
            if mode == "fast":
                waits.append(max(0.0, floor - (now - last)))
            elif mode in ("timer", "concurrent") or mode not in ("alternating", "time_blocked"):
                waits.append(max(0.0, self.interval_for(b) - (now - last)))
        if mode == "alternating":
            waits.append(0.0)  # the next eligible bird is picked on the next tick
        if mode == "time_blocked":
            block = float(self.cfg.run.turn_seconds)
            if self._block_owner in eligible:
                left = max(0.0, block - (now - self._block_started))
                owner_wait = max(0.0, self.interval_for(self._block_owner)
                                 - (now - self._last_nudge.get(self._block_owner, 0.0)))
                waits.append(min(left, owner_wait) if owner_wait > 0 else 0.0)
            else:
                waits.append(0.0)
        return round(min(waits), 1) if waits else None

    def reset_rotation(self) -> None:
        """Forget round-robin / time-block state (called when the run mode changes)."""
        self._rr_index = 0
        self._block_owner = None
        self._block_started = 0.0

    # --- nudging ----------------------------------------------------------------------

    def _working_task_id(self, bird_id: str) -> int | None:
        """The id of the in_progress task assigned to `bird_id`, if any (#188).

        A scheduler nudge then carries that task into the activation, so the task's
        project workspace picks the bird's cwd/tool scope. Several in-progress tasks
        -> the highest-priority one (list_tasks orders open work by priority, id)."""
        try:
            tasks = self.roost.store.list_tasks(status="in_progress", assignee=bird_id)
        except Exception:
            log.exception("could not look up the in-progress task for %s", bird_id)
            return None
        return tasks[0].id if tasks else None

    def nudge(self, bird_id: str, reason: str = "nudge") -> None:
        """Fire an activation for a bird concurrently (non-blocking)."""
        self._last_nudge[bird_id] = self._now()
        self._nudges += 1
        task = asyncio.create_task(self.roost.trigger_bird(
            bird_id, reason=reason, task_id=self._working_task_id(bird_id)))
        self._in_flight.add(task)
        task.add_done_callback(self._in_flight.discard)

    def _nudge_after(self, bird_id: str, delay: float) -> None:
        """Nudge `bird_id` after `delay` seconds (stagger), still counting as in flight."""
        task = asyncio.create_task(self._delayed_nudge(bird_id, delay))
        self._in_flight.add(task)
        task.add_done_callback(self._in_flight.discard)

    async def _delayed_nudge(self, bird_id: str, delay: float) -> None:
        await asyncio.sleep(max(0.0, delay))
        # the room may have been paused / the bird paused while waiting: the trigger
        # path skips a paused bird anyway, so just nudge
        self.nudge(bird_id, "nudge")

    async def tick(self) -> list[str]:
        """One scheduler step: nudge every bird that is due. Returns the nudged ids."""
        if not self.running and self._task is None and not getattr(self, "_manual", False):
            return []
        # shifts: rotate / open a vote / elect when due, then deliver the queue for the new shift
        if self.roost.shifts.enabled:
            try:
                if self.roost.shifts.election_due() and not self._election_running:
                    # an election can take a long span (election_span_seconds): run it in the
                    # background so the scheduler keeps nudging while the birds vote.
                    self._election_running = True
                    task = asyncio.create_task(self._run_election_bg())
                    self._in_flight.add(task)
                    task.add_done_callback(self._in_flight.discard)
                new_shift = self.roost.shifts.maybe_rotate()
                cur = self.roost.shifts.active_id()
                if new_shift or (cur is not None and cur != self._last_delivered_shift):
                    # rotated, or changed out-of-band (a shift_vote closing at critical mass,
                    # an operator command): deliver the inputs queued for the new shift
                    await self.deliver_shift_queue()
                if cur is not None:
                    self._last_delivered_shift = cur
            except Exception:
                log.exception("shift handling failed")
        now = self._now()
        ids = self.due(now)
        # bound concurrency
        active = len(self._in_flight)
        cap = int(self.cfg.run.concurrent_max) if self.roost.mode in ("concurrent", "fast", "timer") else 1
        stagger = float(getattr(self.cfg.run, "nudge_stagger_seconds", 0.0) or 0.0)
        if self.roost.mode != "timer":
            stagger = 0.0
        sent: list[str] = []
        for i, bid in enumerate(ids):
            if active >= cap:
                break
            if stagger > 0.0 and i > 0:
                # spread the tick's nudges so a single local endpoint is not hit with
                # several cold long prefills at once (each still counts as in flight)
                self._nudge_after(bid, stagger * i)
            else:
                self.nudge(bid, "nudge")
            sent.append(bid)
            active += 1
        if sent and self.roost.mode in ("timer", "concurrent", "fast"):
            await self.roost.emit("nudged", birds=sent, mode=self.roost.mode)
        return sent

    async def _run_election_bg(self) -> None:
        try:
            await self.roost.run_election()
        except Exception:
            log.exception("scheduled election failed")
        finally:
            self._election_running = False
            try:
                await self.deliver_shift_queue()
            except Exception:
                log.exception("queue delivery after scheduled election failed")

    async def deliver_shift_queue(self) -> int:
        """Deliver queued inputs to the birds of the currently active shift.

        Called when a shift becomes active: each queued trigger for a bird on shift is
        fired now (as a `mentioned`/`command` activation), then removed from the queue.
        """
        shifts = self.roost.shifts
        if not shifts.enabled:
            return 0
        sh = shifts.active_shift()
        if sh is None:
            return 0
        delivered = 0
        for bid in list(sh.birds):
            rows = shifts.take_pending(bid)
            for r in rows:
                delivered += 1
                task = asyncio.create_task(self.roost.trigger_bird(
                    bid, reason=r.get("reason") or "mentioned", trigger_text=r.get("text") or "",
                    source_bird=r.get("source"), source_name=r.get("source_name")))
                self._in_flight.add(task)
                task.add_done_callback(self._in_flight.discard)
        if delivered:
            await self.roost.emit("shift_queue_delivered", shift=sh.id, count=delivered)
        return delivered

    async def change_shift(self, shift_id: str | None = None) -> str | None:
        """Force a shift change now (by id, or rotate to the next), then deliver the queue."""
        shifts = self.roost.shifts
        if not shifts.enabled:
            return None
        if shift_id is None:
            new = shifts.rotate()
        else:
            if shifts.shift(shift_id) is None:
                raise ValueError(f"unknown shift {shift_id!r}")
            shifts._activate(shift_id, reason="command")
            new = shift_id
        await self.deliver_shift_queue()
        return new

    # --- lifecycle --------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        out: dict[str, Any] = {"running": self.running, "mode": self.roost.mode,
                               "nudges": self._nudges, "in_flight": len(self._in_flight),
                               "last_nudge": {k: round(v, 1) for k, v in self._last_nudge.items()},
                               "block_owner": self._block_owner, "rr_index": self._rr_index}
        if self.roost.mode == "time_blocked":
            left = max(0.0, float(self.cfg.run.turn_seconds) - (self._now() - self._block_started))
            out["block_seconds_left"] = round(left, 1)
        out["next_due_in"] = self.next_due_in()
        return out

    async def start(self) -> None:
        if self.running:
            return
        self.running = True
        self._started_at = self._now()
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self.running = False
        if self._stop_event:
            self._stop_event.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except (TimeoutError, asyncio.CancelledError):
                self._task.cancel()
            self._task = None
        for t in list(self._in_flight):
            t.cancel()
        self._in_flight.clear()

    async def _loop(self) -> None:
        """The scheduler's own tick loop (plus periodic maintenance)."""
        tick_s = max(0.05, float(self.cfg.run.min_interval_seconds))
        # tick a little faster than the floor so `fast` mode is responsive
        sleep_s = min(0.5, tick_s)
        last_maintenance = 0.0
        while self.running:
            try:
                await self.tick()
            except Exception:
                log.exception("scheduler tick failed")
            # maintenance at most every 30 s (summaries/pruning have their own throttles)
            if self._now() - last_maintenance >= 30.0:
                last_maintenance = self._now()
                try:
                    await self.roost.maintenance()
                except Exception:
                    log.exception("maintenance failed")
            try:
                await asyncio.sleep(sleep_s)
            except asyncio.CancelledError:
                break

    async def run_once(self) -> list[str]:
        """Manually run one tick (tests / CLI)."""
        self._manual = True
        try:
            return await self.tick()
        finally:
            self._manual = False

"""Health and degeneration detection.

Degeneration = the bird repeating itself, spinning without progress, or producing
empty turns. A bird with score >= threshold is marked unhealthy and skipped by the
scheduler until its cooldown expires or it recovers.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from .models import parse_ts, utcnow


def _norm(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def jaccard_trigrams(a: str, b: str) -> float:
    """Similarity of two texts by word-trigram Jaccard (0..1)."""
    ta, tb = _norm(a), _norm(b)
    def tri(t: list[str]) -> set[str]:
        if len(t) < 3:
            return {" ".join(t)} if t else set()
        return {" ".join(t[i:i + 3]) for i in range(len(t) - 2)}
    sa, sb = tri(ta), tri(tb)
    if not sa and not sb:
        return 1.0
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


@dataclass
class TurnRecord:
    text: str
    acted: bool  # whether a state-mutating tool was called / a message posted
    ts: str = field(default_factory=utcnow)


@dataclass
class HealthReport:
    bird_id: str
    state: str
    healthy: bool
    score: float
    reason: str = ""
    last_active_at: str | None = None
    intent: str | None = None
    turn_count: int = 0
    error_count: int = 0
    cooldown_until: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"bird_id": self.bird_id, "state": self.state, "healthy": self.healthy,
                "score": round(self.score, 3), "reason": self.reason,
                "last_active_at": self.last_active_at, "intent": self.intent,
                "turn_count": self.turn_count, "error_count": self.error_count,
                "cooldown_until": self.cooldown_until}


class DegeneracyDetector:
    """Tracks a bird's recent turns and computes a degeneration score in 0..1."""

    def __init__(self, window: int = 4, threshold: float = 0.8, dup_similarity: float = 0.85):
        self.window = window
        self.threshold = threshold
        self.dup_similarity = dup_similarity
        self._history: dict[str, deque[TurnRecord]] = {}

    def history(self, bird_id: str) -> deque[TurnRecord]:
        if bird_id not in self._history:
            self._history[bird_id] = deque(maxlen=max(2, self.window))
        return self._history[bird_id]

    def record(self, bird_id: str, text: str, acted: bool) -> None:
        h = self.history(bird_id)
        # don't record a pure no-op with empty text as a new turn? we do: it's a signal
        h.append(TurnRecord(text=text, acted=acted))

    def focus_ratio(self, bird_id: str) -> float:
        """How centred the bird is on one repeating text (0..1).

        A high ratio means it is reciting the same thing or one word over and over.
        A bird that legitimately repeats a fixed calling (e.g. a study loop) will not
        trip this on content alone because `acted` matters in the score.
        """
        h = self.history(bird_id)
        if not h:
            return 0.0
        texts = [r.text for r in h if r.text.strip()]
        if not texts:
            return 0.0
        # fraction of near-duplicate pairs among the last turns
        sims = []
        for i in range(len(h)):
            for j in range(i + 1, len(h)):
                sims.append(jaccard_trigrams(h[i].text or "", h[j].text or ""))
        dup = sum(1 for s in sims if s >= self.dup_similarity) / max(1, len(sims))
        return dup

    def score(self, bird_id: str) -> tuple[float, str]:
        """Compute the current degeneration score and a reason."""
        h = self.history(bird_id)
        if not h:
            return 0.0, ""
        n = len(h)
        dup_ratio = 0.0
        acted_count = sum(1 for r in h if r.acted)
        if acted_count == 0:
            # repeated text only counts as degeneration when nothing is being done
            dup_ratio = self.focus_ratio(bird_id)
        empty = sum(1 for r in h if not r.text.strip() and not r.acted)
        no_progress = 0
        for r in reversed(h):
            if r.acted:
                break
            no_progress += 1
        # weighted blend: repetition dominates, then no-progress runs, then empty turns
        score = (0.55 * dup_ratio
                 + 0.30 * min(1.0, no_progress / max(1, self.window))
                 + 0.15 * (empty / max(1, n)))
        reason = ""
        if dup_ratio >= self.dup_similarity:
            reason = "repeating itself"
        elif no_progress >= self.window:
            reason = "consecutive turns without progress"
        elif empty >= max(2, n - 1):
            reason = "empty turns"
        return max(0.0, min(1.0, score)), reason

    def reset(self, bird_id: str) -> None:
        self._history.pop(bird_id, None)

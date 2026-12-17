"""Memory: per-bird notes (via store) and a shared long-term store with embeddings,
importance, decay and aging out. Embeddings are pluggable (hash by default, or an
OpenAI-compatible embeddings endpoint)."""

from __future__ import annotations

import hashlib
import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from .config import MemoryConfig, RoostConfig
from .models import Memory, parse_ts
from .store import Store

# --- embeddings ------------------------------------------------------------------------


class Embedder:
    """Base embedder: returns a list of floats."""

    name = "base"

    def embed(self, text: str) -> list[float]:  # pragma: no cover - interface
        raise NotImplementedError


class HashEmbedder(Embedder):
    """Deterministic feature-hashing embedder (no dependencies, offline).

    Tokenises into lower-cased word unigrams + character trigrams, hashes each
    into `dim` buckets with a sign, and L2-normalises. Similar texts map to
    similar vectors, which is enough for a working association signal.
    """

    name = "hash"

    def __init__(self, dim: int = 256):
        self.dim = dim

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = _tokens(text)
        for tok in tokens:
            h = int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest(), "big")
            idx = h % self.dim
            sign = 1.0 if (h >> 63) & 1 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec


class OpenAIEmbedder(Embedder):
    """An OpenAI-compatible embeddings endpoint (e.g. a LiteLLM embeddings route)."""

    name = "openai"

    def __init__(self, base_url: str, api_key: str, model: str, dim: int | None = None,
                 client: httpx.Client | None = None):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.dim = dim
        self._client = client or httpx.Client(timeout=30.0)

    def embed(self, text: str) -> list[float]:
        resp = self._client.post(
            f"{self.base_url}/v1/embeddings",
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            json={"model": self.model, "input": text[:8000]},
        )
        resp.raise_for_status()
        data = resp.json()
        vec = data["data"][0]["embedding"]
        return list(vec)


class NullEmbedder(Embedder):
    name = "none"

    def embed(self, text: str) -> list[float]:
        return []


def _words(text: str) -> list[str]:
    """Lower-cased word tokens only (no character trigrams)."""
    return re.findall(r"[a-z0-9_]+", text.lower())


def _tokens(text: str) -> list[str]:
    words = _words(text)
    toks: list[str] = list(words)
    for w in words:
        if len(w) >= 3:
            padded = f"^{w}$"
            toks.extend(padded[i:i + 3] for i in range(len(padded) - 2))
    return toks


def _pack(vec: list[float]) -> bytes:
    import struct
    return struct.pack(f"<{len(vec)}f", *vec)


def _unpack(blob: bytes | None) -> list[float]:
    if not blob:
        return []
    import struct
    n = len(blob) // 4
    return list(struct.unpack(f"<{n}f", blob[: n * 4]))


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def make_embedder(cfg: MemoryConfig, roost_cfg: RoostConfig | None = None) -> Embedder:
    """Build the configured embedder, falling back to hash when unavailable."""
    if cfg.embed_provider == "openai" and roost_cfg is not None:
        prov, model = roost_cfg.route(cfg.embed_model)
        return OpenAIEmbedder(prov.base_url, prov.resolved_key(), model, dim=cfg.embed_dim)
    if cfg.embed_provider == "none":
        return NullEmbedder()
    return HashEmbedder(cfg.embed_dim)


# --- memory manager ----------------------------------------------------------------------


class MemoryManager:
    """Write, recall (hybrid embedding + keyword), boost, decay and evict memories."""

    def __init__(self, store: Store, cfg: MemoryConfig | None = None,
                 embedder: Embedder | None = None):
        self.store = store
        self.cfg = cfg or MemoryConfig()
        self.embedder = embedder or HashEmbedder(self.cfg.embed_dim)

    # --- decay math ------------------------------------------------------------------

    def decayed_strength(self, m: Memory, now: datetime | None = None) -> float:
        """Strength after exponential decay since the later of creation/last access."""
        now = now or datetime.now(UTC)
        anchor = parse_ts(m.last_accessed_at) if m.last_accessed_at else parse_ts(m.ts)
        dt_hours = max(0.0, (now - anchor).total_seconds() / 3600.0)
        half_life = max(1e-6, self.cfg.half_life_hours)
        return float(m.strength) * (0.5 ** (dt_hours / half_life))

    def expiry_time(self, m: Memory, now: datetime | None = None) -> str | None:
        """When a memory's strength will fall below the evict threshold."""
        now = now or datetime.now(UTC)
        s = max(1e-9, float(m.strength))
        thr = max(1e-9, self.cfg.evict_threshold)
        if s <= thr:
            return now.isoformat().replace("+00:00", "Z")
        periods = math.log(thr / s, 0.5)  # number of half-lives until it hits the threshold
        dt = timedelta(hours=periods * self.cfg.half_life_hours)
        return (now + dt).isoformat().replace("+00:00", "Z")

    def add(self, text: str, scope: str = "group", author_id: str = "system",
            importance: float | None = None, meta: dict[str, Any] | None = None) -> Memory:
        importance = self.cfg.default_importance if importance is None else importance
        vec = self.embedder.embed(text)
        m = Memory(scope=scope, author_id=author_id, text=text, importance=importance,
                   strength=importance, embedding=_pack(vec) if vec else None,
                   embedding_model=self.embedder.name if vec else None, meta=meta or {})
        m.expires_at = self.expiry_time(m)
        return self.store.add_memory(m)

    def _effective(self, m: Memory, now: datetime | None = None) -> float:
        """Current decayed strength (unaccessed memories decay on read, stored lazily)."""
        return self.decayed_strength(m, now)

    def recall(self, query: str, scope: str | None = None, limit: int | None = None,
               now: datetime | None = None, prune: bool | None = None) -> list[tuple[Memory, float]]:
        """Hybrid recall: embedding cosine + keyword overlap, weighted by decayed strength.

        Aged-out (below threshold) memories are excluded and marked aged out.
        """
        now = now or datetime.now(UTC)
        limit = limit or self.cfg.recall_limit
        if prune is None:
            prune = self.cfg.prune_on_recall
        q_words = set(_words(query))
        q_vec = self.embedder.embed(query) if self.embedder.name != "none" else []
        scored: list[tuple[Memory, float]] = []
        for m in self.store.list_memories(scope=scope, include_aged=False):
            strength = self._effective(m, now)
            if strength < self.cfg.evict_threshold:
                if prune:
                    self.store.update_memory(m.id, aged_out=True, strength=strength)
                continue
            emb_score = cosine(q_vec, _unpack(m.embedding)) if q_vec and m.embedding else 0.0
            # keyword overlap on WORD tokens only: character trigrams add noise
            m_words = set(_words(m.text))
            kw = len(q_words & m_words) / (len(q_words) + 1e-9) if q_words else 0.0
            score = (0.55 * max(0.0, emb_score) + 0.45 * kw) * (0.3 + 0.7 * strength)
            if score > 0:
                scored.append((m, score))
        # deterministic ordering: score, then stronger/important/newer memories first
        scored.sort(
            key=lambda p: (
                p[1],
                self._effective(p[0], now),
                float(p[0].importance),
                parse_ts(p[0].ts).timestamp(),
                p[0].id or 0,
            ),
            reverse=True,
        )
        return scored[:limit]

    def touch(self, m: Memory, now: datetime | None = None) -> Memory:
        """A recall bumped strength: apply decay since the last access, then add the boost."""
        now = now or datetime.now(UTC)
        strength = min(1.0, self._effective(m, now) + self.cfg.access_boost)
        self.store.update_memory(m.id, strength=strength, access_count=m.access_count + 1,
                                 last_accessed_at=now.isoformat().replace("+00:00", "Z"),
                                 expires_at=self.expiry_time(Memory(ts=m.ts, strength=strength), now))
        m.strength = strength
        m.access_count += 1
        m.last_accessed_at = now.isoformat().replace("+00:00", "Z")
        return m

    def sweep(self, now: datetime | None = None) -> int:
        """Mark every memory whose decayed strength is below threshold as aged out."""
        now = now or datetime.now(UTC)
        n = 0
        for m in self.store.list_memories(include_aged=False):
            s = self._effective(m, now)
            if s < self.cfg.evict_threshold:
                self.store.update_memory(m.id, aged_out=True, strength=s)
                n += 1
        return n

    def prompt_block(self, scope: str | None = None, now: datetime | None = None,
                     limit: int | None = None) -> str:
        """A short block of the strongest live memories for inclusion in a prompt."""
        now = now or datetime.now(UTC)
        items = []
        for m in self.store.list_memories(scope=scope, include_aged=False):
            s = self._effective(m, now)
            if s >= self.cfg.evict_threshold:
                items.append((s, m))
        items.sort(
            key=lambda p: (
                p[0],
                float(p[1].importance),
                parse_ts(p[1].ts).timestamp(),
                p[1].id or 0,
            ),
            reverse=True,
        )
        items = items[: limit or 12]
        if not items:
            return ""
        return "\n".join(f"- {m.text}" for _, m in items)

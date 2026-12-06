"""Semantic cache: embed the last user message and reuse the answer to an
earlier, similar enough question (cosine similarity >= threshold).

Only for single-turn requests without tools: the key is one user message,
so a conversation's earlier turns (which change what the answer should be)
would otherwise be ignored. The namespace already pins team, alias, system
prompt and answer settings, so only the user's question is compared.

Storage: entries are appended to a Redis stream per namespace (embedding +
timestamp), answers are separate keys with a TTL. Each gateway instance keeps
an in-memory matrix of the namespace's embeddings and pulls only new stream
entries before a lookup, so a lookup is one XRANGE plus one matrix-vector
product. Brute force is fine up to the configured `max_entries` (5000 x 384
floats = 7.5 MB per namespace); beyond that a vector index (pgvector, Redis
Stack) would be the next step.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass, field

import numpy as np
from redis.exceptions import RedisError

from relay.cache.embeddings import Embedder

log = logging.getLogger("relay.cache")


@dataclass
class _Mirror:
    last_id: bytes = b"0-0"
    ids: list[str] = field(default_factory=list)
    ts: list[float] = field(default_factory=list)
    vectors: list[np.ndarray] = field(default_factory=list)
    matrix: np.ndarray | None = None

    def add(self, entry_id: str, ts: float, vec: np.ndarray, cap: int) -> None:
        self.ids.append(entry_id)
        self.ts.append(ts)
        self.vectors.append(vec)
        if len(self.ids) > cap:
            del self.ids[:-cap], self.ts[:-cap], self.vectors[:-cap]
        self.matrix = None


@dataclass
class SemanticHit:
    completion: dict
    score: float


class SemanticCache:
    def __init__(self, redis, embedder: Embedder, *, threshold: float, ttl_s: int, max_entries: int,
                 clock=time.time):
        self.redis = redis
        self.embedder = embedder
        self.threshold = threshold
        self.ttl_s = ttl_s
        self.max_entries = max_entries
        self.clock = clock
        self._mirrors: dict[str, _Mirror] = {}

    async def _sync(self, ns: str) -> _Mirror:
        mirror = self._mirrors.setdefault(ns, _Mirror())
        entries = await self.redis.xrange(f"sem:{ns}:entries", min=b"(" + mirror.last_id, max="+")
        for entry_id, fields in entries:
            mirror.last_id = entry_id
            mirror.add(fields[b"id"].decode(), float(fields[b"ts"]),
                       np.frombuffer(fields[b"vec"], dtype=np.float32), self.max_entries)
        return mirror

    async def lookup(self, ns: str, text: str, vec: np.ndarray | None = None) -> SemanticHit | None:
        try:
            mirror = await self._sync(ns)
            if not mirror.ids:
                return None
            if vec is None:
                vec = (await self.embedder.embed([text]))[0]
            if mirror.matrix is None:
                mirror.matrix = np.vstack(mirror.vectors)
            scores = mirror.matrix @ vec
            scores[np.array(mirror.ts) < self.clock() - self.ttl_s] = -1.0  # expired
            best = int(np.argmax(scores))
            if scores[best] < self.threshold:
                return None
            raw = await self.redis.get(f"sem:{ns}:answer:{mirror.ids[best]}")
            if raw is None:
                return None
            return SemanticHit(json.loads(raw), float(scores[best]))
        except RedisError as exc:
            log.warning("semantic cache unavailable: %s", exc)
            return None

    async def store(self, ns: str, text: str, completion: dict, vec: np.ndarray | None = None) -> None:
        try:
            if vec is None:
                vec = (await self.embedder.embed([text]))[0]
            entry_id = uuid.uuid4().hex
            await self.redis.set(f"sem:{ns}:answer:{entry_id}", json.dumps(completion), ex=self.ttl_s)
            await self.redis.xadd(
                f"sem:{ns}:entries",
                {"id": entry_id, "ts": str(self.clock()), "vec": np.asarray(vec, dtype=np.float32).tobytes()},
                maxlen=self.max_entries, approximate=True,
            )
            await self.redis.expire(f"sem:{ns}:entries", self.ttl_s * 2)
        except RedisError as exc:
            log.warning("semantic cache unavailable: %s", exc)

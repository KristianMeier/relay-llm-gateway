"""Text embeddings for the semantic cache.

FastEmbedder runs a small multilingual sentence-transformer locally (ONNX on
CPU, via fastembed): no data leaves the machine and nothing is billed.
HashEmbedder is a deterministic bag-of-words stand-in for tests.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import threading
from typing import Protocol

import numpy as np


class Embedder(Protocol):
    dim: int

    async def embed(self, texts: list[str]) -> np.ndarray:
        """Unit-length float32 vectors, one row per text."""
        ...


def _normalize(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (m / norms).astype(np.float32)


class FastEmbedder:
    _shared: dict[tuple, "FastEmbedder"] = {}

    @classmethod
    def shared(cls, model: str, cache_dir: str | None = None) -> "FastEmbedder":
        """One loaded model per process, shared by the semantic cache and
        the local embeddings provider."""
        key = (model, cache_dir)
        if key not in cls._shared:
            cls._shared[key] = cls(model, cache_dir)
        return cls._shared[key]

    def __init__(self, model: str, cache_dir: str | None = None):
        self.model_name = model
        self.cache_dir = cache_dir
        self._model = None
        self._lock = threading.Lock()
        self.dim = 0

    def _load(self):
        with self._lock:
            if self._model is None:
                from fastembed import TextEmbedding  # heavy import, only when used

                self._model = TextEmbedding(self.model_name, cache_dir=self.cache_dir)
                self.dim = len(next(iter(self._model.embed(["warm-up"]))))
        return self._model

    def embed_sync(self, texts: list[str]) -> np.ndarray:
        return _normalize(np.array(list(self._load().embed(texts)), dtype=np.float32))

    async def embed(self, texts: list[str]) -> np.ndarray:
        return await asyncio.to_thread(self.embed_sync, texts)


class HashEmbedder:
    """Hashes words into a fixed number of buckets. Same words = same vector."""

    def __init__(self, dim: int = 256):
        self.dim = dim

    def embed_sync(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            for word in re.findall(r"\w+", text.lower()):
                h = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=4).digest(), "little")
                out[i, h % self.dim] += 1.0
        return _normalize(out)

    async def embed(self, texts: list[str]) -> np.ndarray:
        return self.embed_sync(texts)

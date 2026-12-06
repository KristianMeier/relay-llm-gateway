"""In-process embeddings with fastembed (ONNX on CPU). No network, no cost.

Config:

    providers:
      local-embed:
        type: local
        models: [sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2]
        options: {cache_dir: ...}   # optional, where the model is downloaded

The model is downloaded once (about 0.2 GB) on first use. This provider has
no chat models.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from relay.cache.embeddings import FastEmbedder
from relay.errors import ProviderError
from relay.providers.base import Provider, embedding_response


class LocalEmbeddingProvider(Provider):
    supports_embeddings = True

    def _no_chat(self) -> ProviderError:
        return ProviderError(f"{self.name} only serves embeddings", provider=self.name, kind="config")

    async def chat(self, req: dict, model: str) -> dict:
        raise self._no_chat()

    async def stream(self, req: dict, model: str) -> AsyncIterator[dict]:
        raise self._no_chat()
        yield {}  # pragma: no cover - makes this an async generator

    async def embed(self, inputs: list[str], model: str, body: dict) -> dict:
        embedder = FastEmbedder.shared(model, self.config.options.get("cache_dir"))
        vectors = await embedder.embed(inputs)
        # fastembed doesn't report token counts; words are a fair stand-in.
        return embedding_response(model, vectors, sum(len(t.split()) for t in inputs))

"""The gateway core: resolve a model name to targets and call them through
the retry/fallback router."""

from __future__ import annotations

from relay.config import Settings, Target
from relay.errors import BadRequest, ModelNotFound
from relay.providers import Provider, build_provider
from relay.routing.circuit_breaker import CircuitBreaker
from relay.routing.fallback import Attempt, FallbackRouter, RetryPolicy, StreamResult


class Gateway:
    def __init__(self, settings: Settings, *, sleep=None, clock=None):
        self.settings = settings
        rel = settings.reliability
        self.providers: dict[str, Provider] = {
            name: build_provider(name, cfg, default_max_tokens=settings.default_max_tokens)
            for name, cfg in settings.providers.items()
        }
        breaker_kw = {"clock": clock} if clock else {}
        self.breakers = {
            name: CircuitBreaker(name, rel.breaker_failure_threshold, rel.breaker_reset_s, **breaker_kw)
            for name in self.providers
        }
        router_kw = {"sleep": sleep} if sleep else {}
        self.router = FallbackRouter(
            self.providers,
            self.breakers,
            RetryPolicy(rel.max_attempts, rel.base_delay_s, rel.max_delay_s),
            first_chunk_timeout_s=rel.first_chunk_timeout_s,
            **router_kw,
        )

    def targets(self, body: dict) -> list[Target]:
        model = body.get("model")
        if not isinstance(model, str) or not model:
            raise BadRequest("'model' is required")
        targets = self.settings.resolve(model)
        if not targets:
            raise ModelNotFound(f"The model '{model}' does not exist", code="model_not_found")
        return targets

    async def chat(self, body: dict) -> tuple[dict, Target, list[Attempt]]:
        return await self.router.chat(body, self.targets(body))

    def embedding_targets(self, body: dict) -> list[Target]:
        targets = [t for t in self.targets(body) if self.providers[t.provider].supports_embeddings]
        if not targets:
            raise BadRequest(f"The model '{body['model']}' has no embeddings", code="model_not_supported")
        return targets

    async def embed(self, inputs: list[str], body: dict) -> tuple[dict, Target, list[Attempt]]:
        return await self.router.embed(inputs, body, self.embedding_targets(body))

    async def open_stream(self, body: dict) -> StreamResult:
        return await self.router.open_stream(body, self.targets(body))

    async def aclose(self) -> None:
        for p in self.providers.values():
            await p.aclose()

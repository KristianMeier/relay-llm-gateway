"""The gateway core: resolve a model name to targets and call a provider."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

from relay.config import Settings, Target
from relay.errors import BadRequest, ModelNotFound
from relay.providers import Provider, build_provider


@dataclass
class StreamResult:
    target: Target
    first: dict | None
    rest: AsyncIterator[dict]


class Gateway:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.providers: dict[str, Provider] = {
            name: build_provider(name, cfg, default_max_tokens=settings.default_max_tokens)
            for name, cfg in settings.providers.items()
        }

    def targets(self, body: dict) -> list[Target]:
        model = body.get("model")
        if not isinstance(model, str) or not model:
            raise BadRequest("'model' is required")
        targets = self.settings.resolve(model)
        if not targets:
            raise ModelNotFound(f"The model '{model}' does not exist", code="model_not_found")
        return targets

    async def chat(self, body: dict) -> tuple[dict, Target]:
        target = self.targets(body)[0]
        return await self.providers[target.provider].chat(body, target.model), target

    async def open_stream(self, body: dict) -> StreamResult:
        """Start a stream and wait for its first chunk, so that upstream
        errors surface before the client gets a 200."""
        target = self.targets(body)[0]
        it = aiter(self.providers[target.provider].stream(body, target.model))
        try:
            first = await anext(it)
        except StopAsyncIteration:
            first = None
        return StreamResult(target, first, it)

    async def aclose(self) -> None:
        for p in self.providers.values():
            await p.aclose()

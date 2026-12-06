from relay.config import ProviderConfig
from relay.providers.anthropic import AnthropicProvider
from relay.providers.base import Provider
from relay.providers.fake import FakeProvider
from relay.providers.local import LocalEmbeddingProvider
from relay.providers.ollama import OllamaProvider
from relay.providers.openai_compat import OpenAICompatProvider

ADAPTERS: dict[str, type[Provider]] = {
    "anthropic": AnthropicProvider,
    "openai_compat": OpenAICompatProvider,
    "ollama": OllamaProvider,
    "fake": FakeProvider,
    "local": LocalEmbeddingProvider,
}


def build_provider(name: str, config: ProviderConfig, *, default_max_tokens: int) -> Provider:
    return ADAPTERS[config.type](name, config, default_max_tokens=default_max_tokens)


__all__ = ["Provider", "build_provider", "ADAPTERS"]

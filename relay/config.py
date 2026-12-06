"""Gateway configuration: providers, model aliases and defaults.

Loaded from a YAML file (RELAY_CONFIG, default ./relay.yaml). Secrets are
never in the YAML: a provider names the environment variable that holds its
key (`api_key_env`), and that variable comes from `.env` or the environment.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field


class ProviderConfig(BaseModel):
    type: Literal["anthropic", "openai_compat", "ollama", "fake"]
    base_url: str | None = None
    api_key_env: str | None = None
    timeout_s: float = 60.0
    connect_timeout_s: float = 5.0
    # Models this provider serves, listed by /v1/models as "<provider>/<model>".
    models: list[str] = Field(default_factory=list)
    # Adapter-specific settings (e.g. the fake provider's behaviour).
    options: dict = Field(default_factory=dict)

    def api_key(self) -> str | None:
        return os.environ.get(self.api_key_env) if self.api_key_env else None


class Target(BaseModel):
    provider: str
    model: str


class AliasConfig(BaseModel):
    """A model name clients can use. `targets` is tried in order (fallback chain)."""

    targets: list[Target]
    description: str = ""


class ReliabilityConfig(BaseModel):
    max_attempts: int = 2           # calls per target, first try included
    base_delay_s: float = 0.2       # backoff window for the first retry
    max_delay_s: float = 2.0        # backoff window cap
    first_chunk_timeout_s: float = 30.0  # stream: max wait for the first content
    breaker_failure_threshold: int = 5   # consecutive failures that open a breaker
    breaker_reset_s: float = 30.0        # open -> half-open after this pause


class Settings(BaseModel):
    providers: dict[str, ProviderConfig]
    aliases: dict[str, AliasConfig] = Field(default_factory=dict)
    default_max_tokens: int = 4096
    reliability: ReliabilityConfig = Field(default_factory=ReliabilityConfig)

    @classmethod
    def load(cls, path: str | os.PathLike | None = None) -> "Settings":
        path = Path(path or os.environ.get("RELAY_CONFIG", "relay.yaml"))
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        return cls.model_validate(raw)

    def resolve(self, model: str) -> list[Target]:
        """Map a client model name to an ordered list of targets.

        Either an alias from config, or "<provider>/<model>" to address a
        provider directly. Returns [] if the name is unknown.
        """
        if model in self.aliases:
            return list(self.aliases[model].targets)
        provider, sep, upstream = model.partition("/")
        if sep and provider in self.providers and upstream:
            return [Target(provider=provider, model=upstream)]
        return []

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
    type: Literal["anthropic", "openai_compat", "ollama", "fake", "local"]
    base_url: str | None = None
    api_key_env: str | None = None
    timeout_s: float = 60.0
    connect_timeout_s: float = 5.0
    # Concurrent connections to this provider. httpx defaults to 100, which
    # caps throughput at 100 / latency (50 requests/s for 2 s answers).
    max_connections: int = 1000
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
    # Semantic cache only for aliases marked safe: answers that don't depend
    # on who asks or when (FAQ, docs, translations), never on personal data.
    semantic_cache: bool = False


class ReliabilityConfig(BaseModel):
    max_attempts: int = 2           # calls per target, first try included
    base_delay_s: float = 0.2       # backoff window for the first retry
    max_delay_s: float = 2.0        # backoff window cap
    first_chunk_timeout_s: float = 30.0  # stream: max wait for the first content
    breaker_failure_threshold: int = 5   # consecutive failures that open a breaker
    breaker_reset_s: float = 30.0        # open -> half-open after this pause


class AuthConfig(BaseModel):
    required: bool = True          # false: no API key needed (local dev only)
    default_rpm: int = 60          # requests per minute per key
    default_tpm: int = 100_000     # tokens per minute per key
    budget_warn_ratio: float = 0.8


class CacheConfig(BaseModel):
    exact_enabled: bool = True
    exact_ttl_s: int = 3600
    semantic_threshold: float = 0.97   # chosen from evals/semantic_cache (see README)
    semantic_ttl_s: int = 3600
    semantic_max_entries: int = 5000   # per namespace (team + alias + system prompt)
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    embedding_cache_dir: str | None = None


class SmartRoutingConfig(BaseModel):
    """The `auto` alias: classify each request easy/hard, then send it to
    the `easy` or `hard` alias."""

    alias: str = "auto"
    easy: str = "fast"
    hard: str = "smart"
    classifier: Literal["llm", "local"] = "local"
    llm_alias: str = "fast"            # the cheap model that judges (classifier: llm)
    local_model_path: str = "relay/routing/easy_hard.json"   # trained by evals/routing/train_classifier.py
    hard_threshold: float = 0.5        # local: P(hard) at or above this goes to `hard`
    on_error: Literal["easy", "hard"] = "hard"   # if the classifier fails


PiiKind = Literal["cpr", "card", "phone", "email"]
ALL_PII: list[PiiKind] = ["cpr", "card", "phone", "email"]


class OutputRule(BaseModel):
    """A check on the model's answer, before placeholders are restored.

    type pii:   personal data in the answer. Input is masked, so anything
                found here came from the model, not from the user.
    type regex: any text matching `pattern`.
    action block: the answer is replaced (finish_reason content_filter).
    action mask:  the match is replaced by a label such as [CPR].
    """

    name: str
    type: Literal["pii", "regex"] = "pii"
    entities: list[PiiKind] = Field(default_factory=lambda: list(ALL_PII))
    pattern: str | None = None
    action: Literal["block", "mask"] = "block"


class GuardrailsConfig(BaseModel):
    enabled: bool = True
    # Masked before anything leaves the gateway (provider, cache, logs).
    entities: list[PiiKind] = Field(default_factory=lambda: list(ALL_PII))
    restore: bool = True             # put the real values back into the answer
    log_masked_prompt: bool = True   # keep the masked last user message in the call log
    output_rules: list[OutputRule] = Field(default_factory=list)
    block_message: str = "Svaret blev stoppet af relay's output-politik."


class LearnConfig(BaseModel):
    """The learning site (frontend/). Its endpoints need no key, so turn it
    on only in a local demo with fake providers."""

    primary: str
    backup: str
    team: str = "Læringssiden"
    team_budget_dkk: float = 10_000
    budget_team: str = "Læringssiden, lille budget"
    small_budget_dkk: float = 5
    small_rpm: int = 5


class Price(BaseModel):
    input_usd_per_mtok: float
    output_usd_per_mtok: float


class Settings(BaseModel):
    providers: dict[str, ProviderConfig]
    aliases: dict[str, AliasConfig] = Field(default_factory=dict)
    default_max_tokens: int = 4096
    reliability: ReliabilityConfig = Field(default_factory=ReliabilityConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    cache: CacheConfig = Field(default_factory=CacheConfig)
    smart_routing: SmartRoutingConfig | None = None
    guardrails: GuardrailsConfig | None = None
    learn: LearnConfig | None = None
    # Overridden by the DATABASE_URL / REDIS_URL environment variables.
    database_url: str = "sqlite+aiosqlite:///./data/privat.db"
    redis_url: str = "redis://localhost:6379/0"
    usd_to_dkk: float = 6.5
    # Price per model, keyed "<provider>/<model>" or just "<model>".
    prices: dict[str, Price] = Field(default_factory=dict)

    @classmethod
    def load(cls, path: str | os.PathLike | None = None) -> "Settings":
        path = Path(path or os.environ.get("RELAY_CONFIG", "relay.yaml"))
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        settings = cls.model_validate(raw)
        settings.database_url = os.environ.get("DATABASE_URL", settings.database_url)
        settings.redis_url = os.environ.get("REDIS_URL", settings.redis_url)
        return settings

    def resolve(self, model: str) -> list[Target]:
        """Map a client model name to an ordered list of targets.

        Either an alias from config, or "<provider>/<model>" to address a
        provider directly. Returns [] if the name is unknown.
        """
        if model in self.aliases:
            return list(self.aliases[model].targets)
        if self.smart_routing and model == self.smart_routing.alias:
            # Either side may be chosen; the router picks one per request.
            hard = self.aliases.get(self.smart_routing.hard)
            return list(hard.targets) if hard else []
        provider, sep, upstream = model.partition("/")
        if sep and provider in self.providers and upstream:
            return [Target(provider=provider, model=upstream)]
        return []

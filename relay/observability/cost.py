"""Price per call from the price table in config (USD per million tokens,
converted to DKK with `usd_to_dkk`)."""

from __future__ import annotations

import logging

from relay.config import Settings

log = logging.getLogger("relay.cost")

FREE_PROVIDER_TYPES = {"ollama", "fake", "local"}


class Pricing:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._warned: set[str] = set()

    def cost_dkk(self, provider: str, model: str, prompt_tokens: int, completion_tokens: int) -> float:
        prices = self.settings.prices
        price = prices.get(f"{provider}/{model}") or prices.get(model)
        if price is None:
            cfg = self.settings.providers.get(provider)
            if cfg is None or cfg.type not in FREE_PROVIDER_TYPES:
                if f"{provider}/{model}" not in self._warned:
                    self._warned.add(f"{provider}/{model}")
                    log.warning("no price for %s/%s: counted as 0 DKK", provider, model)
            return 0.0
        usd = (prompt_tokens * price.input_usd_per_mtok + completion_tokens * price.output_usd_per_mtok) / 1e6
        return usd * self.settings.usd_to_dkk

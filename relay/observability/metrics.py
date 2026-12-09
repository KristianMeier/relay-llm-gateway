"""Prometheus metrics, served on GET /metrics.

Labels hold model, provider and team names, never prompt text. Each app has
its own registry, so tests don't share counters.
"""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Histogram
from prometheus_client.core import GaugeMetricFamily

from relay.config import Target
from relay.routing.circuit_breaker import CLOSED, HALF_OPEN, OPEN

BREAKER_VALUE = {CLOSED: 0, HALF_OPEN: 1, OPEN: 2}
LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120)


class _BreakerCollector:
    """Reads the breakers at scrape time instead of tracking every change."""

    def __init__(self, gateway):
        self.gateway = gateway

    def collect(self):
        state = GaugeMetricFamily("relay_circuit_breaker_state",
                                  "Circuit breaker per provider: 0 closed, 1 half-open, 2 open", labels=["provider"])
        failures = GaugeMetricFamily("relay_circuit_breaker_failures",
                                     "Consecutive failures counted by the breaker", labels=["provider"])
        for name, b in self.gateway.breakers.items():
            state.add_metric([name], BREAKER_VALUE.get(b.current_state(), 0))
            failures.add_metric([name], b.failures)
        yield state
        yield failures


class Metrics:
    def __init__(self, gateway=None):
        r = self.registry = CollectorRegistry()
        self.requests = Counter(
            "relay_requests", "Chat and embedding requests by outcome",
            ["team", "model", "provider", "status", "cache"], registry=r)
        self.latency = Histogram(
            "relay_request_duration_seconds", "Time from admission to the last byte (streams: whole stream)",
            ["model", "stream", "cache"], buckets=LATENCY_BUCKETS, registry=r)
        self.tokens = Counter("relay_tokens", "Tokens by direction", ["team", "model", "provider", "type"],
                              registry=r)
        self.cost = Counter("relay_cost_dkk", "Price of calls in DKK", ["team", "model", "provider"], registry=r)
        self.attempts = Counter("relay_upstream_attempts", "Calls to providers by outcome",
                                ["provider", "outcome"], registry=r)
        self.cache = Counter("relay_cache_lookups", "Cache lookups: exact, semantic or miss", ["result"], registry=r)
        self.guardrail = Counter("relay_guardrail_events", "Output rules that fired", ["action", "rule"], registry=r)
        self.pii = Counter("relay_pii_masked", "Personal data values masked in requests", ["kind"], registry=r)
        if gateway is not None:
            r.register(_BreakerCollector(gateway))

    def call(self, *, team: str, model: str, target: Target | None, status: str, cache_hit: bool, stream: bool,
             latency_ms: float | None, prompt_tokens: int = 0, completion_tokens: int = 0, cost_dkk: float = 0.0):
        provider = target.provider if target else ""
        cache = "hit" if cache_hit else "miss"
        self.requests.labels(team, model, provider, status, cache).inc()
        if latency_ms is not None:
            self.latency.labels(model, str(stream).lower(), cache).observe(latency_ms / 1000)
        self.side_call(team=team, model=model, provider=provider, prompt_tokens=prompt_tokens,
                       completion_tokens=completion_tokens, cost_dkk=cost_dkk)

    def side_call(self, *, team: str, model: str, provider: str, prompt_tokens: int, completion_tokens: int,
                  cost_dkk: float):
        if prompt_tokens:
            self.tokens.labels(team, model, provider, "prompt").inc(prompt_tokens)
        if completion_tokens:
            self.tokens.labels(team, model, provider, "completion").inc(completion_tokens)
        if cost_dkk:
            self.cost.labels(team, model, provider).inc(cost_dkk)

    def attempt(self, provider: str, outcome: str) -> None:
        self.attempts.labels(provider, outcome).inc()

    def guard(self, session) -> None:
        for kind, n in session.vault.counts.items():
            self.pii.labels(kind).inc(n)
        for tag in session.fired:
            action, _, rule = tag.partition(":")
            self.guardrail.labels(action, rule).inc()

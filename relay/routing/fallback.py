"""Retries and fallback chains.

For each target of an alias, in order:
  * skip it if its provider's circuit breaker is open
  * call it; on a retryable error, retry the same target with exponential
    backoff and full jitter (up to `max_attempts` calls in total)
  * on an error where another provider may do better (retryable, or a
    provider-side config problem), move on to the next target
  * on an error that is the request's fault (400/413/422), stop and return it

Streams: the gateway waits for the first chunk that carries content (text,
a tool call or a finish reason) before committing to a target, so a provider
that fails or stalls before producing anything is replaced without the
client noticing. A failure after content has been sent cannot be hidden and
is reported in-band.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from relay.config import Target
from relay.errors import AllTargetsFailed, ProviderError
from relay.observability.tracing import tracer
from relay.providers import Provider
from relay.routing.circuit_breaker import CircuitBreaker

log = logging.getLogger("relay.fallback")


@dataclass
class RetryPolicy:
    max_attempts: int = 2
    base_delay_s: float = 0.2
    max_delay_s: float = 2.0
    rng: random.Random = field(default_factory=random.Random)

    def delay(self, attempt: int, retry_after: float | None = None) -> float:
        """Delay before retry number `attempt` (1 = first retry): full jitter
        over an exponentially growing window, or the server's Retry-After."""
        if retry_after is not None and retry_after <= self.max_delay_s:
            return retry_after
        window = min(self.max_delay_s, self.base_delay_s * 2 ** (attempt - 1))
        return self.rng.uniform(0, window)


@dataclass
class Attempt:
    provider: str
    model: str
    outcome: str  # ok | error:<kind> | skipped:circuit_open


@dataclass
class StreamResult:
    target: Target
    head: list[dict]
    rest: AsyncIterator[dict]
    attempts: list[Attempt]


def _has_payload(c: dict) -> bool:
    if c.get("usage") is not None and not c.get("choices"):
        return True
    for choice in c.get("choices") or []:
        delta = choice.get("delta") or {}
        if delta.get("content") or delta.get("tool_calls") or choice.get("finish_reason"):
            return True
    return False


class FallbackRouter:
    def __init__(
        self,
        providers: dict[str, Provider],
        breakers: dict[str, CircuitBreaker],
        policy: RetryPolicy,
        *,
        first_chunk_timeout_s: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self.providers = providers
        self.breakers = breakers
        self.policy = policy
        self.first_chunk_timeout_s = first_chunk_timeout_s
        self.sleep = sleep
        self.observer: Callable[[str, str], None] | None = None   # (provider, outcome), for metrics

    def _note(self, attempts: list[Attempt], a: Attempt, span=None) -> None:
        attempts.append(a)
        if span is not None:
            span.set_attribute("relay.outcome", a.outcome)
            if a.outcome != "ok":
                span.set_status(Status(StatusCode.ERROR, a.outcome))
        if self.observer is not None:
            self.observer(a.provider, a.outcome)

    async def _run(self, targets: list[Target], call):
        """Shared retry/fallback loop. `call(provider, target)` performs one attempt."""
        attempts: list[Attempt] = []
        errors: list[ProviderError] = []
        for target in targets:
            breaker = self.breakers[target.provider]
            provider = self.providers[target.provider]
            for attempt in range(1, self.policy.max_attempts + 1):
                if not breaker.allow():
                    self._note(attempts, Attempt(target.provider, target.model, "skipped:circuit_open"))
                    break
                span = tracer.start_span("relay.upstream", attributes={
                    "relay.provider": target.provider, "relay.model": target.model, "relay.attempt": attempt})
                try:
                    with trace.use_span(span, end_on_exit=False):
                        result = await call(provider, target)
                except ProviderError as exc:
                    self._note(attempts, Attempt(target.provider, target.model, f"error:{exc.kind}"), span)
                    span.end()
                    if exc.counts_against_provider:
                        breaker.record_failure()
                    else:
                        breaker.release()
                    if not exc.fallback_ok:
                        raise
                    errors.append(exc)
                    log.info("attempt %d on %s/%s failed: %s", attempt, target.provider, target.model, exc.message)
                    if exc.retryable and attempt < self.policy.max_attempts:
                        await self.sleep(self.policy.delay(attempt, exc.retry_after))
                        continue
                    break
                except BaseException:
                    span.end()
                    breaker.release()
                    raise
                self._note(attempts, Attempt(target.provider, target.model, "ok"), span)
                span.end()
                return result, target, attempts
        summary = "; ".join(e.message for e in errors[-3:]) or "every provider's circuit breaker is open"
        err = AllTargetsFailed(f"All providers failed: {summary}")
        err.attempts = attempts
        raise err

    async def chat(self, body: dict, targets: list[Target]) -> tuple[dict, Target, list[Attempt]]:
        async def call(provider: Provider, target: Target):
            result = await provider.chat(body, target.model)
            self.breakers[target.provider].record_success()
            return result

        return await self._run(targets, call)

    async def embed(self, inputs: list[str], body: dict, targets: list[Target]) -> tuple[dict, Target, list[Attempt]]:
        async def call(provider: Provider, target: Target):
            result = await provider.embed(inputs, target.model, body)
            self.breakers[target.provider].record_success()
            return result

        return await self._run(targets, call)

    async def open_stream(self, body: dict, targets: list[Target]) -> StreamResult:
        async def call(provider: Provider, target: Target):
            it = aiter(provider.stream(body, target.model))
            head: list[dict] = []
            try:
                while True:
                    try:
                        c = await asyncio.wait_for(anext(it), timeout=self.first_chunk_timeout_s)
                    except TimeoutError:
                        raise ProviderError(
                            f"{target.provider} sent no content within {self.first_chunk_timeout_s}s",
                            provider=target.provider, status_code=504, kind="timeout",
                        ) from None
                    head.append(c)
                    if _has_payload(c):
                        break
            except StopAsyncIteration:
                pass
            except BaseException:
                await _close(it)
                raise
            self.breakers[target.provider].record_success()
            return head, it

        (head, it), target, attempts = await self._run(targets, call)
        return StreamResult(target, head, self._watch(it, target), attempts)

    async def _watch(self, it: AsyncIterator[dict], target: Target) -> AsyncIterator[dict]:
        """Pass the rest of a committed stream through; a mid-stream failure
        still counts against the provider's breaker."""
        try:
            async for c in it:
                yield c
        except ProviderError as exc:
            if exc.counts_against_provider:
                self.breakers[target.provider].record_failure()
            raise
        finally:
            await _close(it)


async def _close(it) -> None:
    aclose = getattr(it, "aclose", None)
    if aclose is not None:
        try:
            await aclose()
        except Exception:  # noqa: BLE001 - closing a broken stream must not mask the real error
            pass

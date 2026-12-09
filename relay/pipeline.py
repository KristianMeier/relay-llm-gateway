"""The request pipeline around the gateway core:

    auth -> rate limit -> budget check -> [gateway] -> price -> settle -> log
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from fastapi import Request

from relay.auth.budgets import BudgetExceeded, Budgets, BudgetStatus
from relay.auth.keys import ANONYMOUS, KeyStore, Principal, bearer
from relay.config import Settings, Target
from relay.limits.token_bucket import Admission, RateLimited, TokenBucketLimiter, estimate_prompt_tokens
from relay.observability.calllog import CallLog
from relay.observability.cost import Pricing
from relay.observability.metrics import Metrics

log = logging.getLogger("relay.pipeline")


@dataclass
class Ticket:
    """What admission hands to the rest of the request."""

    principal: Principal
    admission: Admission | None
    budget: BudgetStatus
    prompt_masked: str | None = None   # set only when guardrails mask the request


class Pipeline:
    def __init__(self, settings: Settings, keys: KeyStore, limiter: TokenBucketLimiter, budgets: Budgets,
                 pricing: Pricing, calllog: CallLog):
        self.settings = settings
        self.keys = keys
        self.limiter = limiter
        self.budgets = budgets
        self.pricing = pricing
        self.calllog = calllog
        # Set by the app when guardrails are on: masks personal data in
        # error text before it is logged.
        self.redact = lambda text: text
        self.metrics = Metrics()   # replaced by the app with one that also reads the breakers
        self._tasks: set[asyncio.Task] = set()

    async def authenticate(self, request: Request) -> Principal:
        if not self.settings.auth.required:
            return ANONYMOUS
        return await self.keys.authenticate(bearer(request))

    async def admit(self, p: Principal, body: dict) -> Ticket:
        admission = None
        try:
            if p.key_id is not None:
                admission = await self.limiter.acquire(p.key_id, p.rpm, p.tpm, estimate_prompt_tokens(body))
            budget = await self.budgets.check(p)
        except (RateLimited, BudgetExceeded) as exc:
            if admission is not None:  # admitted by the limiter, then stopped by the budget: refund
                await self.limiter.settle(p.key_id, p.tpm, 0, admission.estimated_tokens)
            self.calllog.record(team_id=p.team_id, key_id=p.key_id, model=str(body.get("model")),
                                stream=bool(body.get("stream")), status="rejected",
                                error=(self.redact(exc.message) or "")[:300])
            self.metrics.call(team=p.team_name, model=str(body.get("model")), target=None,
                              status="rate_limited" if isinstance(exc, RateLimited) else "over_budget",
                              cache_hit=False, stream=bool(body.get("stream")), latency_ms=None)
            raise
        return Ticket(p, admission, budget)

    async def finish(self, ticket: Ticket, body: dict, *, target: Target | None, usage: dict | None,
                     latency_ms: float, attempts: int, error: str | None = None, cache_hit: bool = False,
                     guardrail: str | None = None) -> float:
        p = ticket.principal
        prompt = int((usage or {}).get("prompt_tokens") or 0)
        completion = int((usage or {}).get("completion_tokens") or 0)
        cost = 0.0
        if target is not None and not cache_hit:
            cost = self.pricing.cost_dkk(target.provider, target.model, prompt, completion)
        if ticket.admission is not None:
            await self.limiter.settle(p.key_id, p.tpm, prompt + completion, ticket.admission.estimated_tokens)
        await self.budgets.add(p, cost)
        self.calllog.record(
            team_id=p.team_id, key_id=p.key_id, model=str(body.get("model")),
            provider=target.provider if target else None, upstream_model=target.model if target else None,
            prompt_tokens=prompt, completion_tokens=completion, cost_dkk=cost, latency_ms=latency_ms,
            cache_hit=cache_hit, stream=bool(body.get("stream")), attempts=attempts,
            status="error" if error else "ok", error=(self.redact(error) or "")[:300] if error else None,
            prompt_masked=ticket.prompt_masked, guardrail=guardrail,
        )
        self.metrics.call(team=p.team_name, model=str(body.get("model")), target=target,
                          status="error" if error else "ok", cache_hit=cache_hit, stream=bool(body.get("stream")),
                          latency_ms=latency_ms, prompt_tokens=prompt, completion_tokens=completion, cost_dkk=cost)
        return cost

    def record_side_call(self, ticket: Ticket, model: str, target: Target, usage: dict | None,
                         latency_ms: float) -> None:
        """Book a call the gateway made on the request's behalf (the smart
        router's classifier): priced, added to the budget, logged."""
        p = ticket.principal
        prompt = int((usage or {}).get("prompt_tokens") or 0)
        completion = int((usage or {}).get("completion_tokens") or 0)
        cost = self.pricing.cost_dkk(target.provider, target.model, prompt, completion)
        self.metrics.side_call(team=p.team_name, model=model, provider=target.provider, prompt_tokens=prompt,
                               completion_tokens=completion, cost_dkk=cost)

        async def book():
            await self.budgets.add(p, cost)
            self.calllog.record(team_id=p.team_id, key_id=p.key_id, model=model, provider=target.provider,
                                upstream_model=target.model, prompt_tokens=prompt, completion_tokens=completion,
                                cost_dkk=cost, latency_ms=latency_ms, cache_hit=False, stream=False, attempts=1,
                                status="ok")
        self.background(book())

    def finish_later(self, *args, **kwargs) -> None:
        """For streams: book the call without blocking (or being cancelled
        with) the response generator."""
        self.background(self.finish(*args, **kwargs))

    def background(self, coro) -> None:
        """Run work that the client shouldn't wait for (cache writes)."""
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
        await self.calllog.flush()

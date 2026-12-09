"""POST /v1/chat/completions"""

from __future__ import annotations

import json
import logging
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from relay.cache.service import as_fresh_completion, assemble, completion_to_chunks
from relay.config import Target
from relay.errors import BadRequest, RelayError
from relay.providers.base import include_usage
from relay.sse import SSE_DONE, sse_data

log = logging.getLogger("relay.chat")
router = APIRouter()


def _validate(body) -> dict:
    if not isinstance(body, dict):
        raise BadRequest("Request body must be a JSON object")
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise BadRequest("'messages' must be a non-empty list")
    for m in messages:
        if not isinstance(m, dict) or "role" not in m:
            raise BadRequest("Every message needs a 'role'")
    n = body.get("n")
    if n not in (None, 1):
        raise BadRequest("Only n=1 is supported")
    return body


def _headers(target, attempts, ticket) -> dict:
    return {
        "x-relay-provider": target.provider,
        "x-relay-model": target.model,
        "x-relay-attempts": str(len(attempts)),
        **ticket.budget.headers(),
    }


def _ms(t0: float) -> float:
    return (time.perf_counter() - t0) * 1000


@router.post("/v1/chat/completions")
async def chat_completions(request: Request):
    gateway = request.app.state.gateway
    pipeline = request.app.state.pipeline
    principal = await pipeline.authenticate(request)
    try:
        body = _validate(await request.json())
    except json.JSONDecodeError as exc:
        raise BadRequest("Request body must be valid JSON") from exc
    router = request.app.state.router
    smart = router is not None and router.handles(body)
    if not smart:
        gateway.targets(body)  # unknown model: 404 before spending rate limit
    ticket = await pipeline.admit(principal, body)
    t0 = time.perf_counter()
    extra = {}
    if smart:
        body, decision = await router.route(body)
        extra = decision.headers()
        if decision.target is not None:
            pipeline.record_side_call(ticket, f"{router.config.alias}:classifier", decision.target,
                                      decision.usage, decision.latency_ms)

    cache = request.app.state.cache
    cache_control = request.headers.get("cache-control", "").lower()
    hit = await cache.lookup(principal.team_id, body, cache_control)
    if hit is not None:
        return await _cached_response(pipeline, ticket, body, hit, t0, extra)

    if not body.get("stream"):
        try:
            result, target, attempts = await gateway.chat(body)
        except RelayError as exc:
            await pipeline.finish(ticket, body, target=None, usage=None, latency_ms=_ms(t0),
                                  attempts=len(getattr(exc, "attempts", [])) or 1, error=exc.message)
            raise
        await pipeline.finish(ticket, body, target=target, usage=result.get("usage"), latency_ms=_ms(t0),
                              attempts=len(attempts))
        pipeline.background(cache.store(principal.team_id, body, result, cache_control))
        return JSONResponse(result, headers={**_headers(target, attempts, ticket), "x-relay-cache": "miss", **extra})

    # Always ask upstream for usage (for pricing and limits); pass the usage
    # chunk on only if the client asked for it.
    want_usage = include_usage(body)
    upstream_body = {**body, "stream_options": {**(body.get("stream_options") or {}), "include_usage": True}}
    try:
        opened = await gateway.open_stream(upstream_body)
    except RelayError as exc:
        await pipeline.finish(ticket, body, target=None, usage=None, latency_ms=_ms(t0),
                              attempts=len(getattr(exc, "attempts", [])) or 1, error=exc.message)
        raise

    async def events():
        usage, error, seen = None, None, []
        try:
            for c in opened.head:
                seen.append(c)
                if c.get("usage"):
                    usage = c["usage"]
                if want_usage or c.get("choices"):
                    yield sse_data(c)
            async for c in opened.rest:
                seen.append(c)
                if c.get("usage"):
                    usage = c["usage"]
                if want_usage or c.get("choices"):
                    yield sse_data(c)
        except RelayError as exc:
            # Headers are already sent: report the failure in-band, the way
            # OpenAI does, and end the stream without [DONE].
            log.warning("stream failed mid-way: %s", exc.message)
            error = exc.message
            yield sse_data(exc.to_dict())
            return
        finally:
            pipeline.finish_later(ticket, body, target=opened.target, usage=usage, latency_ms=_ms(t0),
                                  attempts=len(opened.attempts), error=error)
        completed = assemble(seen)
        if completed is not None:
            pipeline.background(cache.store(principal.team_id, body, completed, cache_control))
        yield SSE_DONE

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "x-relay-cache": "miss",
                 **_headers(opened.target, opened.attempts, ticket), **extra},
    )


async def _cached_response(pipeline, ticket, body, hit, t0, extra):
    completion = as_fresh_completion(hit.completion)
    target = Target(provider="cache", model=completion.get("model") or "")
    await pipeline.finish(ticket, body, target=target, usage=None, latency_ms=_ms(t0), attempts=0,
                          cache_hit=True)
    headers = {"x-relay-provider": "cache", "x-relay-model": target.model, "x-relay-attempts": "0",
               "x-relay-cache": hit.kind, "x-relay-cache-score": f"{hit.score:.4f}",
               **ticket.budget.headers(), **extra}
    if not body.get("stream"):
        return JSONResponse(completion, headers=headers)
    chunks = completion_to_chunks(completion, include_usage(body))

    async def replay():
        for c in chunks:
            yield sse_data(c)
        yield SSE_DONE

    return StreamingResponse(replay(), media_type="text/event-stream",
                             headers={"cache-control": "no-cache", **headers})

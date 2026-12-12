"""POST /v1/chat/completions"""

from __future__ import annotations

import json
import logging
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from relay.cache.service import as_fresh_completion, assemble, completion_to_chunks
from relay.config import Target
from relay.observability.tracing import current_trace_id, tracer
from relay.errors import BadRequest, RelayError
from relay.providers.base import include_usage
from relay.routing.smart_router import task_text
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
        # e.g. "fake=error:connection, fake=error:connection, fake-backup=ok"
        "x-relay-path": ", ".join(f"{a.provider}={a.outcome}" for a in attempts),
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
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise BadRequest("Request body must be valid JSON in UTF-8") from exc
    # Mask personal data first: the router, the cache, the provider and the
    # call log only ever see the masked request.
    guard = request.app.state.guardrails
    metrics = pipeline.metrics
    session = None
    if guard is not None:
        with tracer.start_as_current_span("relay.guardrails.mask") as span:
            body, session = guard.mask_request(body)
            span.set_attribute("relay.pii_masked", len(session.vault))
    router = request.app.state.router
    smart = router is not None and router.handles(body)
    if not smart:
        gateway.targets(body)  # unknown model: 404 before spending rate limit
    with tracer.start_as_current_span("relay.admit", attributes={"relay.team": principal.team_name}):
        ticket = await pipeline.admit(principal, body)
    if session is not None and guard.config.log_masked_prompt:
        ticket.prompt_masked = task_text(body)[:500]
    t0 = time.perf_counter()
    extra = {}
    trace_id = current_trace_id()
    if trace_id:
        extra["x-relay-trace-id"] = trace_id
    if smart:
        with tracer.start_as_current_span("relay.route") as span:
            body, decision = await router.route(body)
            span.set_attribute("relay.route", f"{decision.label}:{decision.source}")
        extra = {**extra, **decision.headers()}
        if decision.target is not None:
            pipeline.record_side_call(ticket, f"{router.config.alias}:classifier", decision.target,
                                      decision.usage, decision.latency_ms)

    cache = request.app.state.cache
    cache_control = request.headers.get("cache-control", "").lower()
    with tracer.start_as_current_span("relay.cache.lookup") as span:
        hit = await cache.lookup(principal.team_id, body, cache_control)
        span.set_attribute("relay.cache", hit.kind if hit else "miss")
    metrics.cache.labels(hit.kind if hit else "miss").inc()
    if hit is not None:
        return await _cached_response(pipeline, ticket, body, hit, t0, extra, session)

    if not body.get("stream"):
        try:
            result, target, attempts = await gateway.chat(body)
        except RelayError as exc:
            await pipeline.finish(ticket, body, target=None, usage=None, latency_ms=_ms(t0),
                                  attempts=len(getattr(exc, "attempts", [])) or 1, error=exc.message)
            raise
        to_cache = result
        if session is not None:
            with tracer.start_as_current_span("relay.guardrails.output"):
                to_cache, result = session.process_completion(result)
            extra = {**extra, **session.headers()}
            metrics.guard(session)
        await pipeline.finish(ticket, body, target=target, usage=result.get("usage"), latency_ms=_ms(t0),
                              attempts=len(attempts), guardrail=_fired(session))
        if to_cache is not None:
            pipeline.background(cache.store(principal.team_id, body, to_cache, cache_control))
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

    async def upstream():
        for c in opened.head:
            yield c
        async for c in opened.rest:
            yield c

    filt = session.stream_filter() if session is not None else None

    async def events():
        usage, error, seen = None, None, []
        try:
            async for c in upstream():
                seen.append(c)
                if c.get("usage"):
                    usage = c["usage"]
                out = [c] if filt is None else _filter_chunk(c, filt, guard.config.block_message)
                for o in out:
                    if want_usage or o.get("choices"):
                        yield sse_data(o)
        except RelayError as exc:
            # Headers are already sent: report the failure in-band, the way
            # OpenAI does, and end the stream without [DONE].
            log.warning("stream failed mid-way: %s", exc.message)
            error = exc.message
            yield sse_data(exc.to_dict())
            return
        finally:
            pipeline.finish_later(ticket, body, target=opened.target, usage=usage, latency_ms=_ms(t0),
                                  attempts=len(opened.attempts), error=error, guardrail=_fired(session))
            if session is not None:
                metrics.guard(session)
        completed = assemble(seen)
        if completed is not None and (filt is None or not (filt.blocked or filt.changed)):
            pipeline.background(cache.store(principal.team_id, body, completed, cache_control))
        yield SSE_DONE

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "x-relay-cache": "miss",
                 **_headers(opened.target, opened.attempts, ticket), **extra,
                 **(session.headers() if session is not None else {})},
    )


def _fired(session) -> str | None:
    return ",".join(session.fired)[:100] if session is not None and session.fired else None


def _filter_chunk(c: dict, filt, block_message: str) -> list[dict]:
    """Run one stream chunk through the guardrails. After a block, content
    is dropped, but the stream is still read to the end for its usage."""
    choices = c.get("choices") or []
    if not choices:
        return [c]
    if filt.blocked:
        return []
    choice = choices[0]
    delta = choice.get("delta") or {}
    text = delta.get("content")
    out = filt.feed(text) if isinstance(text, str) else ""
    if choice.get("finish_reason") and not filt.blocked:
        out += filt.flush()
    if filt.blocked:
        stop = {"index": 0, "delta": {"content": "\n\n" + block_message}, "finish_reason": "content_filter",
                "logprobs": None}
        return [{**c, "choices": [stop]}]
    if isinstance(text, str) or out:
        choice = {**choice, "delta": {**delta, "content": out}}
        return [{**c, "choices": [choice, *choices[1:]]}]
    return [c]


async def _cached_response(pipeline, ticket, body, hit, t0, extra, session=None):
    completion = as_fresh_completion(hit.completion)
    if session is not None:
        _, completion = session.process_completion(completion)
        extra = {**extra, **session.headers()}
        pipeline.metrics.guard(session)
    target = Target(provider="cache", model=completion.get("model") or "")
    await pipeline.finish(ticket, body, target=target, usage=None, latency_ms=_ms(t0), attempts=0,
                          cache_hit=True, guardrail=_fired(session))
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

"""POST /v1/embeddings

Same pipeline as chat (auth, rate limits, budget, retry/fallback, call log),
without the cache and guardrails. Targets whose provider has no embeddings
API (Anthropic) are skipped; a model with none left is a 400.

The official OpenAI client asks for `encoding_format: "base64"` by default,
so both float and base64 are returned as asked.
"""

from __future__ import annotations

import base64
import json
import time

import numpy as np
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from relay.errors import BadRequest, RelayError

router = APIRouter()


def _inputs(body) -> list[str]:
    if not isinstance(body, dict):
        raise BadRequest("Request body must be a JSON object")
    raw = body.get("input")
    inputs = [raw] if isinstance(raw, str) else raw
    if not isinstance(inputs, list) or not inputs or not all(isinstance(t, str) for t in inputs):
        raise BadRequest("'input' must be a string or a non-empty list of strings (token arrays are not supported)")
    if any(not t for t in inputs):
        raise BadRequest("'input' must not contain empty strings")
    fmt = body.get("encoding_format", "float")
    if fmt not in ("float", "base64"):
        raise BadRequest("'encoding_format' must be 'float' or 'base64'")
    return inputs


def _as_base64(result: dict) -> dict:
    data = [{**d, "embedding": base64.b64encode(np.asarray(d["embedding"], dtype="<f4").tobytes()).decode()}
            for d in result.get("data") or []]
    return {**result, "data": data}


@router.post("/v1/embeddings")
async def create_embeddings(request: Request):
    gateway = request.app.state.gateway
    pipeline = request.app.state.pipeline
    principal = await pipeline.authenticate(request)
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise BadRequest("Request body must be valid JSON in UTF-8") from exc
    inputs = _inputs(body)
    gateway.embedding_targets(body)  # 400/404 before spending rate limit
    # The limiter estimates tokens from chat messages: present the inputs as one.
    ticket = await pipeline.admit(principal, {"model": body["model"],
                                              "messages": [{"content": "\n".join(inputs)}]})
    t0 = time.perf_counter()
    try:
        result, target, attempts = await gateway.embed(inputs, body)
    except RelayError as exc:
        await pipeline.finish(ticket, body, target=None, usage=None, latency_ms=(time.perf_counter() - t0) * 1000,
                              attempts=len(getattr(exc, "attempts", [])) or 1, error=exc.message)
        raise
    await pipeline.finish(ticket, body, target=target, usage=result.get("usage"),
                          latency_ms=(time.perf_counter() - t0) * 1000, attempts=len(attempts))
    result = {**result, "model": body["model"]}
    if body.get("encoding_format") == "base64":
        result = _as_base64(result)
    return JSONResponse(result, headers={"x-relay-provider": target.provider, "x-relay-model": target.model,
                                         "x-relay-attempts": str(len(attempts)), **ticket.budget.headers()})

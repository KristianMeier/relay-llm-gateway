"""POST /v1/chat/completions"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from relay.errors import BadRequest, RelayError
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


def _headers(target, attempts) -> dict:
    return {
        "x-relay-provider": target.provider,
        "x-relay-model": target.model,
        "x-relay-attempts": str(len(attempts)),
    }


@router.post("/v1/chat/completions")
async def chat_completions(request: Request):
    gateway = request.app.state.gateway
    try:
        body = _validate(await request.json())
    except json.JSONDecodeError as exc:
        raise BadRequest("Request body must be valid JSON") from exc

    if not body.get("stream"):
        result, target, attempts = await gateway.chat(body)
        return JSONResponse(result, headers=_headers(target, attempts))

    opened = await gateway.open_stream(body)

    async def events():
        try:
            for c in opened.head:
                yield sse_data(c)
            async for c in opened.rest:
                yield sse_data(c)
        except RelayError as exc:
            # Headers are already sent: report the failure in-band, the way
            # OpenAI does, and end the stream without [DONE].
            log.warning("stream failed mid-way: %s", exc.message)
            yield sse_data(exc.to_dict())
            return
        yield SSE_DONE

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", **_headers(opened.target, opened.attempts)},
    )

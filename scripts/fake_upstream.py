"""A minimal fake OpenAI-compatible provider over real HTTP, for load and
chaos tests. Plain ASGI so it is much cheaper per request than the gateway.

    LATENCY_MS=200 uvicorn scripts.fake_upstream:app --port 9000 --workers 2

Non-streaming answers come after exactly LATENCY_MS. Streams send the first
chunk after LATENCY_MS, then CHUNKS chunks CHUNK_MS apart.
"""

from __future__ import annotations

import asyncio
import json
import os

LATENCY = float(os.environ.get("LATENCY_MS", "200")) / 1000
CHUNKS = int(os.environ.get("CHUNKS", "20"))
CHUNK_DELAY = float(os.environ.get("CHUNK_MS", "10")) / 1000
USAGE = {"prompt_tokens": 20, "completion_tokens": 20, "total_tokens": 40}


def _chunk(delta: dict, finish: str | None = None, **extra) -> bytes:
    choices = [] if "usage" in extra else [{"index": 0, "delta": delta, "finish_reason": finish}]
    data = {"id": "chatcmpl-fake", "object": "chat.completion.chunk", "created": 1, "model": "fake",
            "choices": choices, **extra}
    return f"data: {json.dumps(data)}\n\n".encode()


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            event = await receive()
            await send({"type": event["type"] + ".complete"})
            if event["type"] == "lifespan.shutdown":
                return
    raw = b""
    while True:
        event = await receive()
        raw += event.get("body", b"")
        if not event.get("more_body"):
            break
    if scope["path"] == "/healthz":
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})
        return
    req = json.loads(raw or b"{}")
    await asyncio.sleep(LATENCY)
    if not req.get("stream"):
        body = json.dumps({
            "id": "chatcmpl-fake", "object": "chat.completion", "created": 1, "model": "fake", "usage": USAGE,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "Et kort svar fra den falske udbyder. " * 3}}],
        }).encode()
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
        return
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/event-stream")]})
    for i in range(CHUNKS):
        if i:
            await asyncio.sleep(CHUNK_DELAY)
        await send({"type": "http.response.body", "body": _chunk({"content": f"ord{i} "}), "more_body": True})
    await send({"type": "http.response.body", "body": _chunk({}, "stop"), "more_body": True})
    if (req.get("stream_options") or {}).get("include_usage"):
        await send({"type": "http.response.body", "body": _chunk({}, usage=USAGE), "more_body": True})
    await send({"type": "http.response.body", "body": b"data: [DONE]\n\n"})

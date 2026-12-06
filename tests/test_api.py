"""HTTP surface of the gateway, using the fake provider and respx."""

import json

import httpx
import respx

from tests.conftest import ANTHROPIC


async def test_fake_chat(client):
    r = await client.post("/v1/chat/completions", json={"model": "echo", "messages": [{"role": "user", "content": "hej"}]})
    assert r.status_code == 200
    assert r.json()["choices"][0]["message"]["content"] == "Echo: hej"
    assert r.headers["x-relay-provider"] == "fake"


async def test_direct_provider_model_name(client):
    r = await client.post("/v1/chat/completions",
                          json={"model": "fake/anything", "messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 200 and r.headers["x-relay-model"] == "anything"


async def test_fake_stream_with_usage(client):
    body = {"model": "echo", "messages": [{"role": "user", "content": "en to tre"}], "stream": True,
            "stream_options": {"include_usage": True}}
    async with client.stream("POST", "/v1/chat/completions", json=body) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        lines = [line async for line in r.aiter_lines() if line.startswith("data: ")]
    assert lines[-1] == "data: [DONE]"
    chunks = [json.loads(line[6:]) for line in lines[:-1]]
    text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks if c["choices"])
    assert text == "Echo: en to tre"
    assert chunks[-1]["usage"]["completion_tokens"] == 4


async def test_validation_errors(client):
    assert (await client.post("/v1/chat/completions", content=b"{nope")).status_code == 400
    r = await client.post("/v1/chat/completions", json={"model": "echo", "messages": []})
    assert r.status_code == 400 and r.json()["error"]["type"] == "invalid_request_error"
    r = await client.post("/v1/chat/completions", json={"model": "ghost", "messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 404 and r.json()["error"]["code"] == "model_not_found"


@respx.mock
async def test_stream_upstream_error_before_first_chunk_is_http_error(client):
    respx.post(f"{ANTHROPIC}/v1/messages").mock(return_value=httpx.Response(529, json={"type": "error"}))
    r = await client.post("/v1/chat/completions",
                          json={"model": "smart", "messages": [{"role": "user", "content": "x"}], "stream": True})
    # Retried, then every target failed: 503 before any stream bytes are sent.
    assert r.status_code == 503 and "529" in r.json()["error"]["message"]


async def test_models_endpoints(client):
    ids = [m["id"] for m in (await client.get("/v1/models")).json()["data"]]
    assert "smart" in ids and "fake/echo" in ids
    assert (await client.get("/v1/models/smart")).status_code == 200
    assert (await client.get("/v1/models/ghost")).status_code == 404

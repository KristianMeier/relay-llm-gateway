"""POST /v1/embeddings across adapters. No real provider is called."""

from __future__ import annotations

import base64

import httpx
import numpy as np
import pytest
import respx
from openai import OpenAI
from sqlalchemy import select

from relay.db import Call
from tests.conftest import OLLAMA, OPENAI, make_settings, serve


def embed_settings():
    s = make_settings()
    s.aliases.update({
        "embed": s.aliases["echo"],
        "oai-embed": s.aliases["oai"],
        "ollama-embed": s.aliases["local"],
        # Anthropic has no embeddings: skipped, the fake serves it.
        "mixed": s.aliases["smart"].model_copy(update={"targets": [*s.aliases["smart"].targets,
                                                                     *s.aliases["echo"].targets]}),
    })
    return s


@pytest.fixture
def settings():
    return embed_settings()


def test_official_client_float_and_base64(live_server):
    client = OpenAI(base_url=live_server + "/v1", api_key="unused")
    r = client.embeddings.create(model="embed", input=["hej verden", "farvel"])  # base64 by default
    assert [d.index for d in r.data] == [0, 1]
    v = np.array(r.data[0].embedding)
    assert v.shape == (64,) and np.linalg.norm(v) == pytest.approx(1.0, abs=1e-5)
    f = client.embeddings.create(model="embed", input="hej verden", encoding_format="float")
    assert np.allclose(f.data[0].embedding, v, atol=1e-6)
    assert r.model == "embed" and r.usage.prompt_tokens == 3


async def test_openai_compat_passthrough_and_base64(make_app):
    vec = [0.5, -0.25, 0.125]
    with respx.mock:
        route = respx.post(f"{OPENAI}/embeddings").respond(200, json={
            "object": "list", "model": "gpt-test",
            "data": [{"object": "embedding", "index": 0, "embedding": vec}],
            "usage": {"prompt_tokens": 2, "total_tokens": 2}})
        async with serve(make_app(embed_settings())) as c:
            r = await c.post("/v1/embeddings", json={"model": "oai-embed", "input": "hej",
                                                     "encoding_format": "base64", "dimensions": 3})
    assert r.status_code == 200 and r.headers["x-relay-provider"] == "openai"
    sent = route.calls[0].request
    assert sent.headers["authorization"] == "Bearer sk-openai-test"
    import json
    assert json.loads(sent.content) == {"model": "gpt-test", "input": ["hej"], "encoding_format": "float",
                                        "dimensions": 3}
    raw = base64.b64decode(r.json()["data"][0]["embedding"])
    assert np.frombuffer(raw, dtype="<f4").tolist() == vec


async def test_ollama_embed(make_app):
    with respx.mock:
        route = respx.post(f"{OLLAMA}/api/embed").respond(200, json={
            "model": "llama3.2", "embeddings": [[0.1, 0.2], [0.3, 0.4]], "prompt_eval_count": 6})
        async with serve(make_app(embed_settings())) as c:
            r = await c.post("/v1/embeddings", json={"model": "ollama-embed", "input": ["a", "b"]})
    assert r.status_code == 200
    assert route.calls[0].request.content == b'{"model":"llama3.2","input":["a","b"]}'
    body = r.json()
    assert [d["embedding"] for d in body["data"]] == [[0.1, 0.2], [0.3, 0.4]]
    assert body["usage"] == {"prompt_tokens": 6, "total_tokens": 6}


async def test_anthropic_targets_are_skipped(make_app):
    async with serve(make_app(embed_settings())) as c:
        r = await c.post("/v1/embeddings", json={"model": "smart", "input": "hej"})
        assert r.status_code == 400 and r.json()["error"]["code"] == "model_not_supported"
        with respx.mock:  # no request may reach Anthropic
            r = await c.post("/v1/embeddings", json={"model": "mixed", "input": "hej"})
        assert r.status_code == 200 and r.headers["x-relay-provider"] == "fake"
        assert r.headers["x-relay-attempts"] == "1"


async def test_fallback_on_failure(make_app):
    s = embed_settings()
    s.providers["broken"] = s.providers["fake"].model_copy(update={"options": {"fail_mode": "error"}})
    from relay.config import Target
    s.aliases["embed"] = s.aliases["embed"].model_copy(
        update={"targets": [Target(provider="broken", model="echo"), *s.aliases["embed"].targets]})
    async with serve(make_app(s)) as c:
        r = await c.post("/v1/embeddings", json={"model": "embed", "input": "hej"})
    assert r.status_code == 200 and r.headers["x-relay-provider"] == "fake"
    assert r.headers["x-relay-attempts"] == "3"  # 2 tries on broken, then fake


@pytest.mark.parametrize("payload", [
    {"model": "embed"},
    {"model": "embed", "input": []},
    {"model": "embed", "input": [1, 2, 3]},
    {"model": "embed", "input": ""},
    {"model": "embed", "input": "x", "encoding_format": "int8"},
])
async def test_bad_input(client, payload):
    r = await client.post("/v1/embeddings", json=payload)
    assert r.status_code == 400


async def test_unknown_model(client):
    r = await client.post("/v1/embeddings", json={"model": "nope", "input": "x"})
    assert r.status_code == 404


async def test_embeddings_are_logged(make_app):
    app = make_app(embed_settings())
    async with serve(app) as c:
        await c.post("/v1/embeddings", json={"model": "embed", "input": "en to tre"})
        await app.state.pipeline.drain()
        async with app.state.db.session() as s:
            (call,) = (await s.scalars(select(Call))).all()
    assert (call.model, call.provider, call.prompt_tokens, call.cost_dkk, call.status) == ("embed", "fake", 3, 0, "ok")


async def test_local_provider_has_no_chat(make_app):
    s = embed_settings()
    s.providers["local-embed"] = s.providers["fake"].model_copy(update={"type": "local", "models": ["m"]})
    async with serve(make_app(s)) as c:
        r = await c.post("/v1/chat/completions", json={"model": "local-embed/m",
                                                       "messages": [{"role": "user", "content": "hej"}]})
    assert r.status_code in (502, 503)
    assert "only serves embeddings" in r.text


def test_local_provider_real_model():
    """Uses the real fastembed model if it is already downloaded; never downloads in tests."""
    import os
    from pathlib import Path

    cache = os.environ.get("FASTEMBED_CACHE_PATH")
    if not cache or not any(Path(cache).glob("*MiniLM*")):
        pytest.skip("fastembed model not downloaded (set FASTEMBED_CACHE_PATH)")
    import asyncio

    from relay.config import ProviderConfig
    from relay.providers.local import LocalEmbeddingProvider

    p = LocalEmbeddingProvider("local-embed", ProviderConfig(type="local", options={"cache_dir": cache}))
    model = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    r = asyncio.run(p.embed(["Hvad er hovedstaden i Norge?", "Hvilken by er Norges hovedstad?"], model, {}))
    a, b = (np.array(d["embedding"]) for d in r["data"])
    assert a.shape == (384,) and float(a @ b) > 0.9

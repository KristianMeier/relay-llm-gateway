"""Phase 4: exact and semantic cache. Semantic tests use HashEmbedder
(bag of words) so they are deterministic and need no model download."""

from __future__ import annotations

import json

import fakeredis
import pytest
from sqlalchemy import select

from relay.cache.embeddings import HashEmbedder
from relay.cache.exact import ExactCache, normalize, request_hash
from relay.cache.semantic import SemanticCache
from relay.cache.service import CacheService, assemble, completion_to_chunks, single_turn_question
from relay.db import Call
from tests.conftest import WEATHER_TOOL, make_settings, serve


def cache_settings(**cache):
    s = make_settings(cache={"semantic_threshold": 0.95, **cache})
    s.aliases["faq"] = s.aliases["echo"].model_copy(update={"semantic_cache": True})
    return s


def ask(text, model="echo", **kw):
    return {"model": model, "messages": [{"role": "user", "content": text}], **kw}


@pytest.fixture
async def relay(make_app):
    app = make_app(cache_settings(), embedder=HashEmbedder())
    async with serve(app) as c:
        c.app = app
        c.fake = app.state.gateway.providers["fake"]
        yield c


async def post(c, body, **headers):
    r = await c.post("/v1/chat/completions", json=body, headers=headers)
    await c.app.state.pipeline.drain()  # cache writes happen in the background
    return r


# -- normalization -------------------------------------------------------------


def test_normalize_ignores_whitespace_stream_and_user():
    a = ask("Hej   verden ", stream=True, user="u1", stream_options={"include_usage": True})
    b = ask("Hej verden")
    assert request_hash(a) == request_hash(b)


def test_normalize_keeps_what_changes_the_answer():
    base = request_hash(ask("Hej verden"))
    assert request_hash(ask("hej verden")) != base
    assert request_hash(ask("Hej verden", temperature=0.2)) != base
    assert request_hash(ask("Hej verden", model="smart")) != base
    assert request_hash(ask("Hej verden", tools=[WEATHER_TOOL])) != base


def test_max_completion_tokens_is_max_tokens():
    assert normalize(ask("x", max_tokens=5)) == normalize(ask("x", max_completion_tokens=5))


# -- exact cache through the API -------------------------------------------------


async def test_exact_hit_skips_upstream(relay):
    r1 = await post(relay, ask("Hvad er 2+2?"))
    r2 = await post(relay, ask("Hvad  er 2+2? "))
    assert r1.headers["x-relay-cache"] == "miss" and r2.headers["x-relay-cache"] == "exact"
    assert r2.headers["x-relay-provider"] == "cache"
    assert relay.fake.calls == 1
    a, b = r1.json(), r2.json()
    assert a["choices"] == b["choices"]
    assert a["id"] != b["id"]  # a cached answer still gets its own id


async def test_no_cache_and_no_store(relay):
    await post(relay, ask("a"), **{"cache-control": "no-store"})
    r = await post(relay, ask("a"))
    assert r.headers["x-relay-cache"] == "miss"  # no-store wrote nothing
    r = await post(relay, ask("a"), **{"cache-control": "no-cache"})
    assert r.headers["x-relay-cache"] == "miss"  # no-cache read nothing
    assert relay.fake.calls == 3


async def test_errors_and_truncated_answers_are_not_cached(relay):
    relay.fake.opts.update(fail_mode="error", error_status=500)
    await post(relay, ask("x"))
    relay.fake.opts.update(fail_mode="none")
    r = await post(relay, ask("x"))
    assert r.status_code == 200 and r.headers["x-relay-cache"] == "miss"


async def test_length_finish_is_not_cached():
    cache = CacheService(cache_settings(), ExactCache(fakeredis.FakeAsyncRedis(), 60), None)
    completion = {"choices": [{"index": 0, "message": {"role": "assistant", "content": "…"},
                               "finish_reason": "length"}]}
    await cache.store(None, ask("x"), completion)
    assert await cache.lookup(None, ask("x")) is None


async def test_teams_do_not_share_cache():
    cache = CacheService(cache_settings(), ExactCache(fakeredis.FakeAsyncRedis(), 60), None)
    completion = {"choices": [{"index": 0, "message": {"role": "assistant", "content": "hemmeligt"},
                               "finish_reason": "stop"}]}
    await cache.store(1, ask("x"), completion)
    assert (await cache.lookup(1, ask("x"))).completion == completion
    assert await cache.lookup(2, ask("x")) is None
    assert await cache.lookup(None, ask("x")) is None


async def test_ttl_is_set():
    redis = fakeredis.FakeAsyncRedis()
    await ExactCache(redis, 120).set("t", ask("x"), {"choices": []})
    (key,) = await redis.keys("cache:exact:*")
    assert 0 < await redis.ttl(key) <= 120


async def test_stream_is_cached_and_replayed(relay):
    r1 = await post(relay, ask("Fortæl en historie", stream=True))
    r2 = await post(relay, ask("Fortæl en historie", stream=True, stream_options={"include_usage": True}))
    assert r1.headers["x-relay-cache"] == "miss" and r2.headers["x-relay-cache"] == "exact"
    assert relay.fake.calls == 1

    def chunks(r):
        return [json.loads(line[6:]) for line in r.text.splitlines()
                if line.startswith("data: ") and line != "data: [DONE]"]

    text1 = "".join(ch["choices"][0]["delta"].get("content") or "" for ch in chunks(r1) if ch["choices"])
    text2 = "".join(ch["choices"][0]["delta"].get("content") or "" for ch in chunks(r2) if ch["choices"])
    assert text1 == text2 == "Echo: Fortæl en historie"
    assert r2.text.endswith("data: [DONE]\n\n")
    assert chunks(r2)[-1]["usage"]["completion_tokens"] > 0  # usage chunk because the client asked

    # ... and a non-stream request with the same question is served from it too
    r3 = await post(relay, ask("Fortæl en historie"))
    assert r3.headers["x-relay-cache"] == "exact"
    assert r3.json()["choices"][0]["message"]["content"] == "Echo: Fortæl en historie"


async def test_tool_calls_survive_the_cache(relay):
    body = ask("Vejret i Aarhus?", tools=[WEATHER_TOOL], tool_choice="required", stream=True)
    await post(relay, body)
    r = await post(relay, {**body, "stream": False})
    assert r.headers["x-relay-cache"] == "exact"
    msg = r.json()["choices"][0]
    assert msg["finish_reason"] == "tool_calls"
    assert msg["message"]["tool_calls"][0]["function"]["name"] == "get_weather"


async def test_cache_hit_is_logged_free(relay):
    await post(relay, ask("pris?", model="echo"))
    await post(relay, ask("pris?", model="echo"))
    async with relay.app.state.db.session() as s:
        calls = (await s.scalars(select(Call).order_by(Call.id))).all()
    assert [c.cache_hit for c in calls] == [False, True]
    assert calls[1].cost_dkk == 0 and calls[1].provider == "cache" and calls[1].attempts == 0


async def test_redis_down_means_no_cache_not_errors(make_app):
    from relay.app import redis_client

    app = make_app(cache_settings(), embedder=HashEmbedder(), redis=redis_client("redis://127.0.0.1:1/0"))
    async with serve(app) as c:
        for model in ("echo", "faq"):
            r = await c.post("/v1/chat/completions", json=ask("hej", model=model))
            assert r.status_code == 200 and r.headers["x-relay-cache"] == "miss"


# -- semantic cache ----------------------------------------------------------------


async def test_semantic_hit_on_safe_alias(relay):
    await post(relay, ask("Hvad er hovedstaden i Norge?", model="faq"))
    r = await post(relay, ask("hvad er HOVEDSTADEN i norge", model="faq"))  # same words, not same bytes
    assert r.headers["x-relay-cache"] == "semantic"
    assert float(r.headers["x-relay-cache-score"]) >= 0.95
    assert r.json()["choices"][0]["message"]["content"] == "Echo: Hvad er hovedstaden i Norge?"
    assert relay.fake.calls == 1


async def test_semantic_miss_below_threshold(relay):
    await post(relay, ask("Hvad er hovedstaden i Norge?", model="faq"))
    r = await post(relay, ask("Hvad er hovedstaden i Sverige?", model="faq"))  # cos = 0.8
    assert r.headers["x-relay-cache"] == "miss"
    assert relay.fake.calls == 2


async def test_semantic_only_for_marked_aliases(relay):
    await post(relay, ask("Hvad er hovedstaden i Norge?", model="echo"))
    r = await post(relay, ask("hvad er hovedstaden i norge", model="echo"))
    assert r.headers["x-relay-cache"] == "miss"
    assert not await relay.app.state.redis.keys("sem:*")


async def test_semantic_ignores_conversations_and_tools(relay):
    convo = {"model": "faq", "messages": [
        {"role": "user", "content": "Hvad er hovedstaden i Norge?"},
        {"role": "assistant", "content": "Oslo."},
        {"role": "user", "content": "Og i Sverige?"}]}
    assert single_turn_question(convo) is None
    assert single_turn_question(ask("x", tools=[WEATHER_TOOL])) is None
    assert single_turn_question({"messages": [{"role": "system", "content": "Kort."},
                                              {"role": "user", "content": " Hej "}]}) == ("Kort.", "Hej")
    await post(relay, ask("Og i Sverige?", model="faq"))
    r = await post(relay, convo)
    assert r.headers["x-relay-cache"] == "miss"


async def test_semantic_separates_system_prompts_and_settings(relay):
    q = "Hvad er hovedstaden i Norge?"
    await post(relay, {"model": "faq", "messages": [{"role": "system", "content": "Svar på dansk."},
                                                    {"role": "user", "content": q}]})
    r = await post(relay, {"model": "faq", "messages": [{"role": "system", "content": "Answer in English."},
                                                        {"role": "user", "content": q.lower()}]})
    assert r.headers["x-relay-cache"] == "miss"
    r = await post(relay, {"model": "faq", "temperature": 0.9, "messages": [
        {"role": "system", "content": "Svar på dansk."}, {"role": "user", "content": q.lower()}]})
    assert r.headers["x-relay-cache"] == "miss"


async def test_semantic_ttl_and_shared_between_instances():
    redis, now = fakeredis.FakeAsyncRedis(), [1000.0]
    emb = HashEmbedder()
    a = SemanticCache(redis, emb, threshold=0.9, ttl_s=60, max_entries=100, clock=lambda: now[0])
    b = SemanticCache(redis, emb, threshold=0.9, ttl_s=60, max_entries=100, clock=lambda: now[0])
    await a.store("ns", "hvor ligger Oslo", {"answer": 1})
    hit = await b.lookup("ns", "Hvor ligger Oslo?")  # another gateway instance sees it
    assert hit is not None and hit.completion == {"answer": 1} and hit.score == pytest.approx(1.0)
    now[0] += 61
    assert await b.lookup("ns", "Hvor ligger Oslo?") is None


async def test_semantic_cap_keeps_newest():
    redis = fakeredis.FakeAsyncRedis()
    sc = SemanticCache(redis, HashEmbedder(), threshold=0.99, ttl_s=600, max_entries=3)
    for i in range(5):
        await sc.store("ns", f"spørgsmål nummer {i}", {"i": i})
    await sc.lookup("ns", "sync")
    assert len(sc._mirrors["ns"].ids) == 3
    assert await sc.lookup("ns", "spørgsmål nummer 0") is None
    assert (await sc.lookup("ns", "spørgsmål nummer 4")).completion == {"i": 4}


# -- stream <-> completion helpers --------------------------------------------------


def test_assemble_and_replay_roundtrip():
    completion = {"id": "c1", "object": "chat.completion", "created": 1, "model": "m",
                  "choices": [{"index": 0, "finish_reason": "tool_calls", "logprobs": None, "message": {
                      "role": "assistant", "content": "Ser efter.",
                      "tool_calls": [{"id": "t1", "type": "function",
                                      "function": {"name": "f", "arguments": "{\"a\": 1}"}}]}}],
                  "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}}
    again = assemble(completion_to_chunks(completion, want_usage=True))
    assert again["choices"] == completion["choices"] and again["usage"] == completion["usage"]


def test_assemble_unfinished_stream_is_none():
    assert assemble([{"id": "x", "choices": [{"index": 0, "delta": {"content": "hal"}}]}]) is None

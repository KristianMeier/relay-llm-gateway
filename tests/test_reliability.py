"""Phase 2: retries, fallback for every failure type, circuit breaker."""

import json
import random

import httpx
import pytest
import respx

from relay.config import Settings
from relay.errors import AllTargetsFailed, ProviderError
from relay.gateway import Gateway
from relay.routing.circuit_breaker import CLOSED, HALF_OPEN, OPEN, CircuitBreaker
from relay.routing.fallback import RetryPolicy
from tests.conftest import ANTHROPIC, anthropic_message, serve

MSG = [{"role": "user", "content": "hej med dig"}]


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def chain_settings(**primary_opts) -> Settings:
    fake = lambda **o: {"type": "fake", "timeout_s": 0.05, "options": o}  # noqa: E731
    return Settings.model_validate({
        "auth": {"required": False},
        "reliability": {"max_attempts": 3, "base_delay_s": 0.001, "max_delay_s": 0.004,
                        "first_chunk_timeout_s": 0.2, "breaker_failure_threshold": 3, "breaker_reset_s": 10},
        "providers": {
            "primary": fake(**primary_opts),
            "secondary": fake(reply="svar fra secondary"),
            "local": fake(reply="svar fra local"),
            "anthropic": {"type": "anthropic", "base_url": ANTHROPIC, "api_key_env": "TEST_ANTHROPIC_KEY"},
        },
        "aliases": {
            "smart": {"targets": [{"provider": "primary", "model": "p"}, {"provider": "secondary", "model": "s"},
                                  {"provider": "local", "model": "l"}]},
            "claude": {"targets": [{"provider": "anthropic", "model": "claude-haiku-5-5"},
                                   {"provider": "secondary", "model": "s"}]},
        },
    })


def make_gateway(clock=None, **primary_opts):
    sleeps = []

    async def sleep(s):
        sleeps.append(s)

    gw = Gateway(chain_settings(**primary_opts), sleep=sleep, clock=clock)
    gw.sleeps = sleeps
    return gw


async def collect(gw, body):
    opened = await gw.open_stream(body)
    chunks = list(opened.head) + [c async for c in opened.rest]
    text = "".join((c["choices"][0]["delta"].get("content") or "") for c in chunks if c["choices"])
    return opened, text


FAILURES = [
    pytest.param({"fail_mode": "error", "error_status": 500}, 3, id="http-500"),
    pytest.param({"fail_mode": "error", "error_status": 529}, 3, id="overloaded-529"),
    pytest.param({"fail_mode": "error", "error_status": 429}, 3, id="rate-limit-429"),
    pytest.param({"fail_mode": "error", "error_status": 401}, 1, id="auth-401-no-retry"),
    pytest.param({"fail_mode": "timeout"}, 3, id="timeout"),
    pytest.param({"fail_mode": "connection"}, 3, id="connection-refused"),
]


@pytest.mark.parametrize(("opts", "primary_calls"), FAILURES)
async def test_fallback_non_streaming(opts, primary_calls):
    gw = make_gateway(**opts)
    result, target, attempts = await gw.chat({"model": "smart", "messages": MSG})
    assert target.provider == "secondary"
    assert result["choices"][0]["message"]["content"] == "svar fra secondary"
    assert [a.provider for a in attempts] == ["primary"] * primary_calls + ["secondary"]
    assert gw.providers["primary"].calls == primary_calls
    assert len(gw.sleeps) == primary_calls - 1  # backoff only between retries


STREAM_FAILURES = [
    *FAILURES,
    pytest.param({"fail_mode": "cut_stream", "cut_after_chunks": 0}, 3, id="stream-cut-before-content"),
    pytest.param({"fail_mode": "stall"}, 3, id="stream-stalls"),
]


@pytest.mark.parametrize(("opts", "primary_calls"), STREAM_FAILURES)
async def test_fallback_streaming(opts, primary_calls):
    gw = make_gateway(**opts)
    opened, text = await collect(gw, {"model": "smart", "messages": MSG, "stream": True})
    assert opened.target.provider == "secondary"
    assert text == "svar fra secondary"
    assert gw.providers["primary"].calls == primary_calls


async def test_slow_but_healthy_provider_is_not_replaced():
    gw = make_gateway(latency_ms=30)
    result, target, _ = await gw.chat({"model": "smart", "messages": MSG})
    assert target.provider == "primary" and result["choices"][0]["message"]["content"] == "Echo: hej med dig"


async def test_bad_request_is_not_retried_or_failed_over():
    gw = make_gateway(fail_mode="error", error_status=400)
    with pytest.raises(ProviderError) as exc:
        await gw.chat({"model": "smart", "messages": MSG})
    assert exc.value.status_code == 400
    assert gw.providers["primary"].calls == 1 and gw.providers["secondary"].calls == 0
    assert gw.breakers["primary"].failures == 0  # the request was bad, not the provider


async def test_whole_chain_down_gives_503():
    gw = make_gateway(fail_mode="connection")
    for name in ("secondary", "local"):
        gw.providers[name].config.options.update(fail_mode="error", error_status=503)
    with pytest.raises(AllTargetsFailed) as exc:
        await gw.chat({"model": "smart", "messages": MSG})
    assert exc.value.status_code == 503


async def test_flaky_provider_recovers_on_retry():
    gw = make_gateway(fail_mode="error", error_status=503, failure_rate=0.5)
    gw.providers["primary"].rng = random.Random(1)  # fails, then succeeds
    _, target, attempts = await gw.chat({"model": "smart", "messages": MSG})
    assert target.provider == "primary"
    assert [a.outcome for a in attempts] == ["error:http", "ok"]


@respx.mock
async def test_real_adapter_retries_529_then_succeeds():
    route = respx.post(f"{ANTHROPIC}/v1/messages").mock(side_effect=[
        httpx.Response(529, json={"type": "error", "error": {"type": "overloaded_error"}}),
        httpx.Response(200, json=anthropic_message([{"type": "text", "text": "ok"}], model="claude-haiku-5-5")),
    ])
    gw = make_gateway()
    result, target, attempts = await gw.chat({"model": "claude", "messages": MSG})
    assert target.provider == "anthropic" and route.call_count == 2
    assert result["choices"][0]["message"]["content"] == "ok"


@respx.mock
async def test_real_adapter_retry_after_header_is_honoured():
    respx.post(f"{ANTHROPIC}/v1/messages").mock(side_effect=[
        httpx.Response(429, headers={"retry-after": "0.003"}, json={}),
        httpx.Response(200, json=anthropic_message([{"type": "text", "text": "ok"}])),
    ])
    gw = make_gateway()
    await gw.chat({"model": "claude", "messages": MSG})
    assert gw.sleeps == [0.003]


@respx.mock
async def test_real_adapter_connection_refused_falls_back():
    respx.post(f"{ANTHROPIC}/v1/messages").mock(side_effect=httpx.ConnectError("refused"))
    gw = make_gateway()
    _, target, _ = await gw.chat({"model": "claude", "messages": MSG})
    assert target.provider == "secondary"


# -- circuit breaker ------------------------------------------------------------


def test_breaker_state_machine():
    clock = FakeClock()
    b = CircuitBreaker("p", failure_threshold=2, reset_timeout_s=5, clock=clock)
    assert b.allow() and b.state == CLOSED
    b.record_failure()
    assert b.state == CLOSED
    b.record_failure()
    assert b.state == OPEN and not b.allow()
    clock.t += 5
    assert b.current_state() == HALF_OPEN
    assert b.allow() and not b.allow()  # exactly one probe
    b.record_failure()
    assert b.state == OPEN  # failed probe re-opens
    clock.t += 5
    assert b.allow()
    b.record_success()
    assert b.state == CLOSED and b.failures == 0


async def test_open_breaker_skips_provider_until_half_open():
    clock = FakeClock()
    gw = make_gateway(clock=clock, fail_mode="connection")
    gw.router.policy.max_attempts = 1
    for _ in range(3):  # threshold 3
        await gw.chat({"model": "smart", "messages": MSG})
    assert gw.breakers["primary"].state == OPEN
    assert gw.providers["primary"].calls == 3

    _, target, attempts = await gw.chat({"model": "smart", "messages": MSG})
    assert target.provider == "secondary"
    assert attempts[0].outcome == "skipped:circuit_open"
    assert gw.providers["primary"].calls == 3  # not called while open

    gw.providers["primary"].config.options["fail_mode"] = "none"  # provider recovers
    clock.t += 10
    _, target, _ = await gw.chat({"model": "smart", "messages": MSG})
    assert target.provider == "primary"  # half-open probe succeeded
    assert gw.breakers["primary"].state == CLOSED


def test_retry_policy_full_jitter_bounds():
    policy = RetryPolicy(max_attempts=5, base_delay_s=0.1, max_delay_s=0.5, rng=random.Random(0))
    for attempt, window in [(1, 0.1), (2, 0.2), (3, 0.4), (4, 0.5), (5, 0.5)]:
        delays = [policy.delay(attempt) for _ in range(200)]
        assert all(0 <= d <= window for d in delays)
        assert max(delays) > window * 0.8  # really spread over the window
    assert policy.delay(1, retry_after=0.3) == 0.3
    assert policy.delay(1, retry_after=60) <= 0.1  # too long: ignore, use backoff


# -- over HTTP -------------------------------------------------------------------


@pytest.fixture
async def chain_client(make_app):
    async with serve(make_app(chain_settings())) as c:
        yield c


async def test_cut_after_content_is_reported_in_band(chain_client):
    await chain_client.post("/admin/providers/primary/fake", json={"fail_mode": "cut_stream", "cut_after_chunks": 1})
    async with chain_client.stream("POST", "/v1/chat/completions",
                                   json={"model": "smart", "messages": MSG, "stream": True}) as r:
        assert r.status_code == 200
        lines = [line async for line in r.aiter_lines() if line.startswith("data: ")]
    assert json.loads(lines[1][6:])["choices"][0]["delta"]["content"] == "Echo:"
    assert "error" in json.loads(lines[-1][6:])  # no silent truncation
    assert "data: [DONE]" not in lines


async def test_admin_simulator_and_health(chain_client):
    r = await chain_client.post("/admin/providers/primary/fake", json={"fail_mode": "connection"})
    assert r.json()["options"]["fail_mode"] == "connection"
    r = await chain_client.post("/v1/chat/completions", json={"model": "smart", "messages": MSG})
    assert r.status_code == 200 and r.headers["x-relay-provider"] == "secondary"
    assert r.headers["x-relay-attempts"] == "4"
    health = (await chain_client.get("/admin/health")).json()["providers"]
    assert health["primary"]["consecutive_failures"] == 3 and health["primary"]["state"] == "open"
    assert (await chain_client.post("/admin/providers/primary/fake", json={"bogus": 1})).status_code == 400
    assert (await chain_client.post("/admin/providers/anthropic/fake", json={})).status_code == 404


async def test_admin_key_is_enforced(chain_client, monkeypatch):
    monkeypatch.setenv("RELAY_ADMIN_KEY", "s3cret")
    assert (await chain_client.get("/admin/health")).status_code == 401
    ok = await chain_client.get("/admin/health", headers={"authorization": "Bearer s3cret"})
    assert ok.status_code == 200


async def test_provider_connections_are_split_over_small_pools():
    from relay.config import ProviderConfig
    from relay.providers import build_provider

    p = build_provider("x", ProviderConfig(type="openai_compat", base_url="https://x.test/v1", max_connections=640),
                       default_max_tokens=100)
    pools = p.client._transport.pools
    assert len(pools) == 32 and all(t._pool._max_connections == 20 for t in pools)
    with respx.mock() as mock:
        mock.post("https://x.test/v1/chat/completions").mock(return_value=httpx.Response(200, json={"choices": []}))
        for _ in range(3):
            await p.chat({"messages": []}, "m")
        assert mock.calls.call_count == 3
    await p.aclose()


async def test_busy_redis_pool_waits_instead_of_failing_open():
    import redis.asyncio as aioredis

    from relay.app import redis_client

    assert isinstance(redis_client("redis://localhost:1/0").connection_pool, aioredis.BlockingConnectionPool)


async def test_relay_yaml_backup_survives_an_open_breaker_on_the_main_model():
    """Both go through OpenRouter, but on two providers with a breaker each."""
    settings = Settings.load("relay.yaml")
    for alias in ("smart", "fast", "faq"):
        first, backup = settings.resolve(alias)[:2]
        assert first.provider != backup.provider
        assert all(t.model in settings.prices for t in (first, backup))

"""Phase 3: API keys, rate limits (token buckets in Redis), budgets, pricing
and the call log."""

import json
import logging

import fakeredis
import pytest
from sqlalchemy import select

from relay.app import redis_client
from relay.auth.keys import hash_key
from relay.config import Settings
from relay.db import ApiKey, Call
from relay.limits.token_bucket import TokenBucketLimiter
from relay.observability.cost import Pricing
from tests.conftest import serve


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def tenancy_settings(**auth) -> Settings:
    return Settings.model_validate({
        "auth": {"required": True, "default_rpm": 3, "default_tpm": 10_000, **auth},
        "usd_to_dkk": 6.0,
        # 25 000 USD per million output tokens: a 2-token echo answer costs 0.30 DKK.
        "prices": {"fake/echo": {"input_usd_per_mtok": 0, "output_usd_per_mtok": 25_000}},
        "providers": {"fake": {"type": "fake"}},
        "aliases": {"echo": {"targets": [{"provider": "fake", "model": "echo"}]}},
    })


@pytest.fixture
def admin_env(monkeypatch):
    monkeypatch.setenv("RELAY_ADMIN_KEY", "admin-secret")
    return {"authorization": "Bearer admin-secret"}


@pytest.fixture
async def tenancy(make_app, admin_env):
    app = make_app(tenancy_settings())
    clock = Clock()
    app.state.pipeline.limiter.clock = clock
    async with serve(app) as c:
        c.app, c.clock, c.admin = app, clock, admin_env
        yield c


async def new_team(c, name="data", budget=100.0, **key_opts):
    team = (await c.post("/admin/teams", json={"name": name, "monthly_budget_dkk": budget}, headers=c.admin)).json()
    key = (await c.post(f"/admin/teams/{team['id']}/keys", json={"user": "ana", **key_opts},
                        headers=c.admin)).json()
    return team, {"authorization": f"Bearer {key['key']}"}, key


def chat(c, auth, content="hej", **extra):
    return c.post("/v1/chat/completions", headers=auth,
                  json={"model": "echo", "messages": [{"role": "user", "content": content}], **extra})


# -- keys ------------------------------------------------------------------------


async def test_requests_need_a_valid_key(tenancy):
    r = await tenancy.post("/v1/chat/completions", json={"model": "echo", "messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 401 and r.json()["error"]["code"] == "missing_api_key"
    r = await chat(tenancy, {"authorization": "Bearer rk-not-a-real-key"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_api_key"
    _, auth, _ = await new_team(tenancy)
    assert (await chat(tenancy, auth)).status_code == 200


async def test_keys_are_stored_hashed_and_can_be_revoked(tenancy):
    _, auth, key = await new_team(tenancy)
    plaintext = key["key"]
    assert plaintext.startswith("rk-") and len(plaintext) > 40
    async with tenancy.app.state.db.session() as s:
        row = await s.scalar(select(ApiKey))
    assert row.key_hash == hash_key(plaintext) and plaintext not in row.key_hash
    assert row.key_prefix == plaintext[:10]
    listed = (await tenancy.get("/admin/keys", headers=tenancy.admin)).json()
    assert plaintext not in json.dumps(listed)
    assert (await chat(tenancy, auth)).status_code == 200
    await tenancy.delete(f"/admin/keys/{key['id']}", headers=tenancy.admin)
    assert (await chat(tenancy, auth)).status_code == 401


async def test_admin_api_requires_admin_key(make_app, monkeypatch):
    monkeypatch.delenv("RELAY_ADMIN_KEY", raising=False)
    async with serve(make_app(tenancy_settings())) as c:
        assert (await c.get("/admin/teams")).status_code == 503  # no admin key configured: closed
        monkeypatch.setenv("RELAY_ADMIN_KEY", "k")
        assert (await c.get("/admin/teams", headers={"authorization": "Bearer wrong"})).status_code == 401
        assert (await c.get("/admin/teams", headers={"authorization": "Bearer k"})).status_code == 200


# -- rate limits ---------------------------------------------------------------------


async def test_requests_per_minute(tenancy):
    _, auth, _ = await new_team(tenancy)  # 3 rpm
    assert [(await chat(tenancy, auth)).status_code for _ in range(3)] == [200, 200, 200]
    r = await chat(tenancy, auth)
    assert r.status_code == 429 and r.json()["error"]["type"] == "rate_limit_error"
    assert 19 <= float(r.headers["retry-after"]) <= 20.5  # one request refills in 60/3 s
    tenancy.clock.t += 20
    assert (await chat(tenancy, auth)).status_code == 200


async def test_tokens_per_minute(tenancy):
    _, auth, _ = await new_team(tenancy, rpm=100, tpm=50)
    long = "ord " * 100  # ~100 estimated tokens: admitted while the bucket is positive...
    assert (await chat(tenancy, auth, long)).status_code == 200
    # The real usage (100 prompt + 101 answer tokens) is settled afterwards and
    # leaves the bucket at 50 - 201 = -151, so the next request must wait
    # until 151 tokens have refilled at 50/min.
    r = await chat(tenancy, auth)
    assert r.status_code == 429 and "tokens/min" in r.json()["error"]["message"]
    wait = float(r.headers["retry-after"])
    assert wait == pytest.approx(151 * 60 / 50, abs=0.01)
    tenancy.clock.t += wait - 1
    assert (await chat(tenancy, auth)).status_code == 429
    tenancy.clock.t += 1.01
    assert (await chat(tenancy, auth)).status_code == 200


async def test_limits_are_per_key(tenancy):
    _, auth_a, _ = await new_team(tenancy, name="a")
    _, auth_b, _ = await new_team(tenancy, name="b")
    for _ in range(3):
        await chat(tenancy, auth_a)
    assert (await chat(tenancy, auth_a)).status_code == 429
    assert (await chat(tenancy, auth_b)).status_code == 200


async def test_token_bucket_refills_continuously_and_settles():
    clock = Clock()
    limiter = TokenBucketLimiter(fakeredis.FakeAsyncRedis(), clock=clock)
    for _ in range(60):
        await limiter.acquire("k", rpm=60, tpm=1000, estimated_tokens=1)
    with pytest.raises(Exception, match="Rate limit"):
        await limiter.acquire("k", rpm=60, tpm=1000, estimated_tokens=1)
    clock.t += 1  # 60 rpm = one request per second
    adm = await limiter.acquire("k", rpm=60, tpm=1000, estimated_tokens=1)
    assert adm.remaining_requests == pytest.approx(0, abs=1e-6)
    # settle: the real usage was 500 tokens more than estimated
    await limiter.settle("k", 1000, actual_tokens=501, estimated_tokens=1)
    adm = await limiter.acquire("k2", rpm=60, tpm=1000, estimated_tokens=0)
    assert adm.remaining_tokens == 1000  # other keys untouched


async def test_limiter_fails_open_when_redis_is_down(caplog):
    broken = redis_client("redis://127.0.0.1:1/0")
    limiter = TokenBucketLimiter(broken)
    with caplog.at_level(logging.WARNING):
        adm = await limiter.acquire("k", rpm=1, tpm=1, estimated_tokens=10)
    assert adm.remaining_requests == float("inf")
    assert "failing open" in caplog.text


# -- budgets and pricing ---------------------------------------------------------------


def test_pricing():
    p = Pricing(tenancy_settings())
    assert p.cost_dkk("fake", "echo", 1000, 2) == pytest.approx(0.30)
    assert p.cost_dkk("fake", "unknown", 1000, 1000) == 0.0


async def test_budget_warns_at_80_and_blocks_at_100_percent(tenancy, caplog):
    _, auth, _ = await new_team(tenancy, budget=1.0, rpm=100)  # each call costs 0.30 DKK
    with caplog.at_level(logging.WARNING, logger="relay.budgets"):
        r1, r2, r3 = [await chat(tenancy, auth) for _ in range(3)]  # 0.30, 0.60, 0.90 spent after
    assert "x-relay-budget-warning" not in r3.headers
    assert float(r3.headers["x-relay-budget-used"]) == pytest.approx(0.6)
    assert "passed 80% of its monthly budget" in caplog.text  # logged once, when 0.90 was reached

    r4 = await chat(tenancy, auth)  # 0.90 spent before: allowed, with a warning
    assert r4.status_code == 200 and "90%" in r4.headers["x-relay-budget-warning"]

    r5 = await chat(tenancy, auth)  # 1.20 spent: blocked
    assert r5.status_code == 402
    assert r5.json()["error"]["type"] == "insufficient_quota"
    assert r5.json()["error"]["code"] == "budget_exceeded"

    await tenancy.put("/admin/teams/1/budget", json={"monthly_budget_dkk": 5.0}, headers=tenancy.admin)
    assert (await chat(tenancy, auth)).status_code == 200  # raised budget applies immediately


async def test_budget_counter_is_rebuilt_from_the_database(tenancy):
    _, auth, _ = await new_team(tenancy, budget=1.0, rpm=100)
    for _ in range(4):
        await chat(tenancy, auth)
    await tenancy.app.state.pipeline.drain()
    await tenancy.app.state.redis.flushall()  # Redis lost its data
    r = await chat(tenancy, auth)
    assert r.status_code == 402  # 1.20 DKK recomputed from the call log


# -- call log and report --------------------------------------------------------------------


async def test_call_log_has_metadata_but_no_prompt_text(tenancy):
    _, auth, _ = await new_team(tenancy)
    await chat(tenancy, auth, "hemmelig besked")
    await chat(tenancy, auth, "streamet besked", stream=True)
    await tenancy.app.state.pipeline.drain()
    async with tenancy.app.state.db.session() as s:
        calls = (await s.scalars(select(Call).order_by(Call.id))).all()
    assert [c.stream for c in calls] == [False, True]
    for c in calls:
        assert c.status == "ok" and c.provider == "fake" and c.upstream_model == "echo"
        assert c.prompt_tokens == 2 and c.completion_tokens == 3
        assert c.cost_dkk == pytest.approx(0.45) and c.latency_ms > 0 and c.cache_hit is False
        row_text = json.dumps({k: str(v) for k, v in vars(c).items()})
        assert "besked" not in row_text


async def test_stream_usage_is_tracked_but_only_sent_when_asked(tenancy):
    _, auth, _ = await new_team(tenancy)
    async with tenancy.stream("POST", "/v1/chat/completions", headers=auth,
                              json={"model": "echo", "stream": True,
                                    "messages": [{"role": "user", "content": "hej"}]}) as r:
        lines = [line async for line in r.aiter_lines() if line.startswith("data: {")]
    assert not any('"usage"' in line for line in lines)


async def test_rejected_calls_are_logged_and_usage_report(tenancy):
    _, auth_a, _ = await new_team(tenancy, name="analyse", budget=10.0)
    _, auth_b, _ = await new_team(tenancy, name="web", budget=0.5)
    for _ in range(3):
        await chat(tenancy, auth_a)
    await chat(tenancy, auth_b)
    await chat(tenancy, auth_b)
    assert (await chat(tenancy, auth_b)).status_code == 402
    report = (await tenancy.get("/admin/usage", headers=tenancy.admin)).json()
    teams = {t["team"]: t for t in report["teams"]}
    assert teams["analyse"]["requests"] == 3 and teams["analyse"]["cost_dkk"] == pytest.approx(0.9)
    assert teams["web"]["ok"] == 2 and teams["web"]["rejected"] == 1
    assert teams["web"]["budget_used"] == pytest.approx(1.2)
    md = (await tenancy.get("/admin/usage?format=markdown", headers=tenancy.admin)).text
    assert "| analyse | 3 |" in md and "## Pr. model" in md
    calls = (await tenancy.get("/admin/calls?limit=2", headers=tenancy.admin)).json()
    assert calls[0]["status"] == "rejected" and calls[0]["team"] == "web"


async def test_call_log_keeps_every_row_under_concurrency(tenancy):
    import asyncio

    _, auth, _ = await new_team(tenancy, rpm=1000)
    results = await asyncio.gather(*[chat(tenancy, auth, f"besked {i}") for i in range(80)])
    assert all(r.status_code == 200 for r in results)
    await tenancy.app.state.pipeline.drain()
    async with tenancy.app.state.db.session() as s:
        assert len((await s.scalars(select(Call))).all()) == 80
    assert tenancy.app.state.pipeline.calllog.dropped == 0

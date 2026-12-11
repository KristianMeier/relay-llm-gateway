"""The learning site's endpoints: what they can do, and what they can't."""

import pytest

from relay.config import Settings
from tests.conftest import make_settings, serve

H = {"x-relay-learn": "1"}


def learn_settings() -> Settings:
    fake = {"type": "fake", "models": ["echo"], "timeout_s": 0.05}
    return make_settings(
        auth={"required": True},
        guardrails={"enabled": True},
        providers={"learn": {**fake}, "learn-backup": {**fake}, "other": {**fake}},
        aliases={"learn": {"targets": [{"provider": "learn", "model": "echo"},
                                       {"provider": "learn-backup", "model": "echo"}]}},
        prices={"learn/echo": {"input_usd_per_mtok": 100_000, "output_usd_per_mtok": 100_000}},
        learn={"primary": "learn", "backup": "learn-backup"},
    )


async def ask(c, key, content="hej med dig"):
    return await c.post("/v1/chat/completions", headers={"authorization": f"Bearer {key}", "cache-control": "no-store"},
                        json={"model": "learn", "messages": [{"role": "user", "content": content}]})


async def session(c, kind="main"):
    return (await c.post("/learn/session", json={"kind": kind}, headers=H)).json()["key"]


async def test_off_without_config(make_app):
    async with serve(make_app(make_settings())) as c:
        assert (await c.get("/learn/state", headers=H)).status_code == 404


async def test_needs_the_custom_header_and_grants_no_cors(make_app):
    async with serve(make_app(learn_settings())) as c:
        assert (await c.get("/learn/state")).status_code == 400
        assert (await c.post("/learn/providers/primary", json={"mode": "down"})).status_code == 400
        pre = await c.options("/learn/providers/primary", headers={
            "origin": "https://evil.test", "access-control-request-method": "POST",
            "access-control-request-headers": "x-relay-learn"})
        assert "access-control-allow-origin" not in pre.headers


@pytest.mark.parametrize("mode,outcome", [("down", "error:connection"), ("hang", "error:timeout")])
async def test_failing_primary_shows_in_the_path(make_app, mode, outcome):
    async with serve(make_app(learn_settings())) as c:
        key = await session(c)
        assert (await ask(c, key)).headers["x-relay-path"] == "learn=ok"
        r = await c.post("/learn/providers/primary", json={"mode": mode}, headers=H)
        assert r.json()["providers"]["primary"]["mode"] == mode
        r = await ask(c, key)
        assert r.status_code == 200 and r.headers["x-relay-path"] == f"learn={outcome}, learn={outcome}, learn-backup=ok"
        for _ in range(3):
            r = await ask(c, key)
        assert r.headers["x-relay-path"] == "learn=skipped:circuit_open, learn-backup=ok"
        p = (await c.get("/learn/state", headers=H)).json()["providers"]["primary"]
        assert p["breaker"] == "open" and p["retry_in_s"] > 0


async def test_other_providers_are_out_of_reach(make_app):
    async with serve(make_app(learn_settings())) as c:
        assert (await c.post("/learn/providers/other", json={"mode": "down"}, headers=H)).status_code == 400


async def test_rate_and_budget_demos(make_app):
    async with serve(make_app(learn_settings())) as c:
        key = await session(c, "rate")
        assert [(await ask(c, key)).status_code for _ in range(6)] == [200] * 5 + [429]

        key = await session(c, "budget")
        codes = [(await ask(c, key)).status_code for _ in range(5)]
        assert codes[0] == 200 and codes[-1] == 402
        b = (await c.post("/learn/budget/refill", headers=H)).json()["budget"]
        assert b["budget_dkk"] == pytest.approx(b["spent_dkk"] + 5, abs=0.01)
        assert (await ask(c, key)).status_code == 200


async def test_database_view_shows_only_the_sites_own_masked_rows(make_app):
    app = make_app(learn_settings())
    async with serve(app) as c:
        team = await app.state.keys.create_team("hemmeligt team", 10)
        other, _ = await app.state.keys.create_key(team.id, "x")
        await ask(c, other, "intern besked")
        key = await session(c)
        await ask(c, key, "Mit CPR er 010203-4321")
        r = await c.get("/learn/db", headers=H)
        t = r.json()["tables"]
    assert "hemmeligt" not in r.text and "intern besked" not in r.text
    assert key not in r.text and "010203" not in r.text
    assert [x["prompt_masked"] for x in t["calls"]["rows"]] == ["Mit CPR er [CPR_1]"]
    assert len(t["api_keys"]["rows"][0]["key_hash_start"]) == 16 and "key_hash" in t["api_keys"]["columns"]

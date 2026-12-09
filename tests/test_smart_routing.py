"""Phase 5: the `auto` alias. Fake providers stand in for the small model,
the big model and the LLM judge; the local classifier is trained on the
spot with HashEmbedder so no model download is needed."""

from __future__ import annotations

import numpy as np
import pytest
from sqlalchemy import select

from relay.cache.embeddings import HashEmbedder
from relay.config import Settings
from relay.db import Call
from relay.routing.smart_router import (
    LocalModel,
    SmartRouter,
    featurize,
    task_text,
    text_features,
    train_logreg,
)
from tests.conftest import make_settings, serve

EASY = ["Hvad er hovedstaden i Norge?", "Oversæt hund til engelsk", "Hvad er 2 plus 2?", "Hej med dig"]
HARD = ["Bevis at kvadratroden af 2 er irrational og forklar hvert trin grundigt",
        "Design en distribueret rate limiter og forklar race conditions og løsninger i detaljer",
        "Analyser fordele og ulemper ved fire dages arbejdsuge for kommunens økonomi og service",
        "Skriv en Python funktion der parser udtryk med parenteser og forklar grammatikken"]


def routing_settings(classifier="local", **sr) -> Settings:
    return make_settings(
        auth={"required": False},
        cache={"exact_enabled": False},
        providers={
            "small": {"type": "fake", "options": {"reply": "lille model"}},
            "big": {"type": "fake", "options": {"reply": "stor model"}},
            "judge": {"type": "fake", "options": {"reply": "HARD"}},
        },
        aliases={
            "fast": {"targets": [{"provider": "small", "model": "s"}]},
            "smart": {"targets": [{"provider": "big", "model": "b"}]},
            "judge": {"targets": [{"provider": "judge", "model": "j"}]},
        },
        prices={"s": {"input_usd_per_mtok": 1, "output_usd_per_mtok": 1},
                "b": {"input_usd_per_mtok": 10, "output_usd_per_mtok": 10},
                "j": {"input_usd_per_mtok": 1, "output_usd_per_mtok": 1}},
        smart_routing={"classifier": classifier, "llm_alias": "judge", **sr},
    )


async def trained_model(embedder) -> LocalModel:
    X = await featurize(embedder, EASY + HARD)
    y = np.array([0] * len(EASY) + [1] * len(HARD), dtype=float)
    w, b = train_logreg(X, y, l2=1e-3, epochs=3000)
    return LocalModel(w, b, "hash")


@pytest.fixture
async def local_app(make_app):
    emb = HashEmbedder()
    app = make_app(routing_settings("local"), embedder=emb)
    app.state.router.model = await trained_model(emb)
    app.state.router.embedder = emb
    async with serve(app) as c:
        c.app = app
        yield c


def ask(text, **kw):
    return {"model": "auto", "messages": [{"role": "user", "content": text}], **kw}


async def test_local_classifier_routes_easy_and_hard(local_app):
    r = await local_app.post("/v1/chat/completions", json=ask("Hvad er hovedstaden i Sverige?"))
    assert r.status_code == 200
    assert r.json()["choices"][0]["message"]["content"] == "lille model"
    assert r.headers["x-relay-route"] == "easy:local" and r.headers["x-relay-provider"] == "small"
    assert float(r.headers["x-relay-route-score"]) < 0.5

    r = await local_app.post("/v1/chat/completions", json=ask(
        "Bevis at der findes uendeligt mange primtal og forklar hvert trin grundigt i detaljer"))
    assert r.json()["choices"][0]["message"]["content"] == "stor model"
    assert r.headers["x-relay-route"] == "hard:local" and r.headers["x-relay-provider"] == "big"


async def test_auto_streams(local_app):
    r = await local_app.post("/v1/chat/completions", json=ask("Hvad er 3 plus 4?", stream=True))
    assert r.headers["x-relay-route"] == "easy:local"
    assert '"lille"' in r.text and r.text.endswith("data: [DONE]\n\n")  # the fake streams word by word


async def test_llm_classifier_and_its_cost_is_booked(make_app):
    app = make_app(routing_settings("llm"))
    async with serve(app) as c:
        r = await c.post("/v1/chat/completions", json=ask("Hvad er hovedstaden i Norge?"))
        assert r.headers["x-relay-route"] == "hard:llm"  # the fake judge always says HARD
        assert r.json()["choices"][0]["message"]["content"] == "stor model"
        app.state.gateway.providers["judge"].opts["reply"] = "easy."
        r = await c.post("/v1/chat/completions", json=ask("Hvad er hovedstaden i Norge?"))
        assert r.headers["x-relay-route"] == "easy:llm"
        await app.state.pipeline.drain()
        async with app.state.db.session() as s:
            calls = (await s.scalars(select(Call).order_by(Call.id))).all()
    models = [c.model for c in calls]
    assert models.count("auto:classifier") == 2 and "smart" in models and "fast" in models
    judge_calls = [c for c in calls if c.model == "auto:classifier"]
    assert all(c.provider == "judge" and c.cost_dkk > 0 for c in judge_calls)


async def test_classifier_failure_goes_to_on_error(make_app):
    app = make_app(routing_settings("llm", on_error="hard"))
    app.state.gateway.providers["judge"].opts.update(fail_mode="error", error_status=500)
    async with serve(app) as c:
        r = await c.post("/v1/chat/completions", json=ask("Hej"))
    assert r.status_code == 200
    assert r.headers["x-relay-route"] == "hard:fallback"


async def test_unparseable_judge_answer_goes_to_on_error(make_app):
    app = make_app(routing_settings("llm", on_error="easy"))
    app.state.gateway.providers["judge"].opts["reply"] = "Det kommer an på"
    async with serve(app) as c:
        r = await c.post("/v1/chat/completions", json=ask("Hej"))
    assert r.headers["x-relay-route"] == "easy:llm"


async def test_missing_local_model_routes_to_on_error(make_app):
    app = make_app(routing_settings("local", local_model_path="does/not/exist.json"))
    async with serve(app) as c:
        r = await c.post("/v1/chat/completions", json=ask("Hej"))
    assert r.headers["x-relay-route"] == "hard:fallback"


async def test_auto_is_listed_and_other_models_untouched(local_app):
    ids = [m["id"] for m in (await local_app.get("/v1/models")).json()["data"]]
    assert "auto" in ids
    r = await local_app.post("/v1/chat/completions",
                             json={"model": "fast", "messages": [{"role": "user", "content": "x"}]})
    assert "x-relay-route" not in r.headers


def test_unknown_alias_in_config_is_rejected(settings):
    s = routing_settings(easy="nope")
    from relay.gateway import Gateway
    with pytest.raises(ValueError, match="nope"):
        SmartRouter(s.smart_routing, Gateway(s))


def test_task_text_takes_last_user_message():
    body = {"messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": "første"},
                         {"role": "assistant", "content": "svar"},
                         {"role": "user", "content": [{"type": "text", "text": "anden"},
                                                      {"type": "image_url", "image_url": {"url": "x"}}]}]}
    assert task_text(body) == "anden"
    assert task_text({"messages": [{"role": "user", "content": "x" * 5000}]}) == "x" * 2000


def test_text_features_see_code_and_length():
    short, code = text_features("Hej"), text_features("def f(x): return [x for x in range(10)] {}")
    assert code[3] > short[3] and code[0] > short[0]


async def test_local_model_save_load_roundtrip(tmp_path):
    emb = HashEmbedder()
    m = await trained_model(emb)
    m.save(tmp_path / "m.json")
    again = LocalModel.load(tmp_path / "m.json")
    X = await featurize(emb, ["Hvad er 2 plus 2?"])
    assert again.proba(X)[0] == pytest.approx(m.proba(X)[0], abs=1e-4)

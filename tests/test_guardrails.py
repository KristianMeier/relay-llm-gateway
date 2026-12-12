"""Phase 6: guardrails. Masking before the provider, restore in the answer,
output rules, and that no raw personal data reaches the provider, the cache
or the call log. All values are made up (cards are published test numbers)."""

from __future__ import annotations

import json

import fakeredis
import httpx
import pytest
import respx
from sqlalchemy import select

from relay.config import GuardrailsConfig, OutputRule
from relay.db import Call, Database
from relay.guardrails.detectors import find, luhn_ok
from relay.guardrails.service import Guardrails, Vault
from tests.conftest import ANTHROPIC, anthropic_sse, anthropic_text_events, make_settings, serve

CPR = "120385-1234"
EMAIL = "mette.hansen@example.dk"
PHONE = "+45 23 45 67 89"
CARD = "4111 1111 1111 1111"


def kinds(text):
    return [(s.kind, s.text) for s in find(text)]


# -- detectors ------------------------------------------------------------------


@pytest.mark.parametrize("text", ["120385-1234", "1203851234", "120385 1234", "CPR: 120385-1234.",
                                  "720385-1234"])   # day + 60: erstatningspersonnummer
def test_cpr_formats(text):
    assert [k for k, _ in kinds(text)] == ["cpr"]


@pytest.mark.parametrize("text", ["320185-1234",          # no 32nd day
                                  "121385-1234",          # no 13th month
                                  "reg. 1234 konto 1203851234",   # bank account
                                  "1234-1203851234",      # reg-nr + account
                                  "ordrenummer 1203851234",
                                  "12038512345"])         # 11 digits
def test_cpr_lookalikes_are_left_alone(text):
    assert [k for k, _ in kinds(text) if k == "cpr"] == []


@pytest.mark.parametrize("text,expected", [
    ("skriv til mette.hansen@example.dk.", "mette.hansen@example.dk"),
    ("Søren.Ågård+faktura@post.eksempel.dk", "Søren.Ågård+faktura@post.eksempel.dk"),
    ("<a.b@c.io>", "a.b@c.io"),
])
def test_email(text, expected):
    assert kinds(text) == [("email", expected)]


@pytest.mark.parametrize("text", ["23456789", "23 45 67 89", "2345 6789", "23-45-67-89", "+45 23 45 67 89",
                                  "+4523456789", "0045 23456789", "(+45) 23 45 67 89", "tlf. 70 10 20 30"])
def test_phone_formats(text):
    assert [k for k, _ in kinds(text)] == ["phone"]


@pytest.mark.parametrize("text", ["CVR 29403473", "CVR-nr.: 29403473", "SE-nr. 29403473", "ordrenr. 34567890",
                                  "kundenummer er 34567890", "Bestillingsnummer: 23098712", "dato 20241231", "12345678", "02345678",
                                  "beløb 2.345.678 kr.", "kl. 14.30", "IP 192.168.10.12", "23 45 67 89 10"])
def test_phone_lookalikes_are_left_alone(text):
    assert kinds(text) == []


@pytest.mark.parametrize("text", ["4111 1111 1111 1111", "4111-1111-1111-1111", "4111111111111111",
                                  "5555 5555 5555 4444", "3782 822463 10005", "6011 1111 1111 1117"])
def test_card_formats(text):
    assert [k for k, _ in kinds(text)] == ["card"]


@pytest.mark.parametrize("text", ["4111 1111 1111 1112",     # Luhn fails
                                  "EAN 5701234567892",       # 57 is no card prefix
                                  "5701234567892"])
def test_card_lookalikes_are_left_alone(text):
    assert [k for k, _ in kinds(text) if k == "card"] == []


def test_card_followed_by_more_digits_is_split():
    # The digit run is 24 digits; the card is the longest valid prefix.
    assert kinds("kort 4111 1111 1111 1111 23 45 67 89")[0] == ("card", CARD)
    assert kinds("kort 4111 1111 1111 1111, tlf. 23 45 67 89") == [("card", CARD), ("phone", "23 45 67 89")]


def test_phone_in_parentheses_leaves_the_parenthesis():
    assert kinds("telefon (+45 23 45 67 89).") == [("phone", "+45 23 45 67 89")]


def test_email_wins_over_digits_inside_it():
    assert kinds("23456789@example.dk") == [("email", "23456789@example.dk")]


def test_luhn():
    assert luhn_ok("4111111111111111") and not luhn_ok("4111111111111112")


# -- masking and restore ----------------------------------------------------------


def guard(**kw):
    return Guardrails(GuardrailsConfig(**kw))


def test_same_value_same_placeholder_in_any_format():
    g, v = guard(), Vault()
    out = g.mask_text(f"{CPR} eller 1203851234, ring {PHONE} / 23456789, {EMAIL} = {EMAIL.upper()}", v)
    assert out == "[CPR_1] eller [CPR_1], ring [TELEFON_1] / [TELEFON_1], [EMAIL_1] = [EMAIL_1]"
    assert v.restore("Svar: [CPR_1], [EMAIL_1], [TELEFON_1], [KORT_9]") == f"Svar: {CPR}, {EMAIL}, {PHONE}, [KORT_9]"


def test_mask_request_covers_every_text_field():
    body = {"model": "echo", "messages": [
        {"role": "system", "content": f"Kunden har CPR {CPR}"},
        {"role": "user", "content": [{"type": "text", "text": f"Mail {EMAIL}"},
                                     {"type": "image_url", "image_url": {"url": "data:..."}}]},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "pay", "arguments": json.dumps({"card": CARD})}}]},
    ]}
    masked, session = guard().mask_request(body)
    dumped = json.dumps(masked, ensure_ascii=False)
    assert CPR not in dumped and EMAIL not in dumped and CARD not in dumped
    assert "[CPR_1]" in dumped and "[EMAIL_1]" in dumped and "[KORT_1]" in dumped
    assert session.headers() == {"x-relay-pii-masked": "3"}
    assert body["messages"][0]["content"].endswith(CPR)   # the client's body is not changed


def test_only_configured_entities_are_masked():
    masked, _ = guard(entities=["cpr"]).mask_request({"messages": [{"role": "user", "content": f"{CPR} {EMAIL}"}]})
    assert masked["messages"][0]["content"] == f"[CPR_1] {EMAIL}"


def test_redact_for_logs():
    assert guard().redact(f"upstream said: bad value {CPR}") == "upstream said: bad value [CPR]"


# -- output rules -------------------------------------------------------------------


RULES = [OutputRule(name="pii_leak", entities=["cpr", "card"], action="block"),
         OutputRule(name="contact_leak", entities=["email", "phone"], action="mask"),
         OutputRule(name="secret", type="regex", pattern=r"(?i)internt fortroligt", action="block")]


def completion(text):
    return {"id": "c1", "object": "chat.completion", "created": 1, "model": "m",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}


def session_for(text_in="hej", **kw):
    return guard(output_rules=RULES, **kw).mask_request({"messages": [{"role": "user", "content": text_in}]})[1]


@pytest.mark.parametrize("answer,rule", [(f"Hans CPR er 010203-4321", "pii_leak"),
                                         (f"Brug kortet {CARD}", "pii_leak"),
                                         ("Det er INTERNT FORTROLIGT", "secret")])
def test_block_rules(answer, rule):
    s = session_for()
    to_cache, final = s.process_completion(completion(answer))
    assert to_cache is None
    assert final["choices"][0]["finish_reason"] == "content_filter"
    assert final["choices"][0]["message"]["content"] == GuardrailsConfig().block_message
    assert s.headers()["x-relay-guardrail"] == f"block:{rule}"


def test_mask_rule():
    s = session_for()
    to_cache, final = s.process_completion(completion("Skriv til info@firma.example eller ring 70 10 20 30."))
    assert final["choices"][0]["message"]["content"] == "Skriv til [EMAIL] eller ring [TELEFON]."
    assert to_cache["choices"][0]["message"]["content"] == "Skriv til [EMAIL] eller ring [TELEFON]."
    assert s.headers()["x-relay-guardrail"] == "mask:contact_leak"


def test_users_own_data_comes_back_and_is_not_a_leak():
    s = session_for(f"Mit CPR er {CPR}")
    to_cache, final = s.process_completion(completion("Dit CPR er [CPR_1]."))
    assert to_cache["choices"][0]["message"]["content"] == "Dit CPR er [CPR_1]."   # cache: masked
    assert final["choices"][0]["message"]["content"] == f"Dit CPR er {CPR}."     # client: restored
    assert "x-relay-guardrail" not in s.headers()


def test_restore_off():
    s = session_for(f"Mit CPR er {CPR}", restore=False)
    _, final = s.process_completion(completion("Dit CPR er [CPR_1]."))
    assert final["choices"][0]["message"]["content"] == "Dit CPR er [CPR_1]."


def feed_in_pieces(filt, text, size):
    out = "".join(filt.feed(text[i:i + size]) for i in range(0, len(text), size))
    return out + filt.flush()


@pytest.mark.parametrize("size", [1, 2, 3, 7, 50])
def test_stream_restores_placeholders_split_over_chunks(size):
    s = session_for(f"Mit CPR er {CPR} og min mail {EMAIL}")
    text = "Tak. Dit CPR er [CPR_1], og vi skriver til [EMAIL_1] snarest. " * 3
    assert feed_in_pieces(s.stream_filter(), text, size) == text.replace("[CPR_1]", CPR).replace("[EMAIL_1]", EMAIL)


@pytest.mark.parametrize("size", [1, 3, 50])
def test_stream_blocks_pii_split_over_chunks(size):
    s = session_for()
    filt = s.stream_filter()
    out = feed_in_pieces(filt, "Lad mig slå det op. " * 5 + "Personen har CPR 010203-4321 i registret.", size)
    assert filt.blocked and "4321" not in out and "010203" not in out
    assert out.startswith("Lad mig slå det op.")


@pytest.mark.parametrize("size", [1, 4, 50])
def test_stream_mask_rule(size):
    s = session_for()
    filt = s.stream_filter()
    out = feed_in_pieces(filt, "Ring til os på 70 10 20 30 i dag.", size)
    assert out == "Ring til os på [TELEFON] i dag." and filt.changed and not filt.blocked


# -- through the API -------------------------------------------------------------------


def guarded_settings(**kw):
    return make_settings(guardrails={"output_rules": [r.model_dump() for r in RULES], **kw})


@pytest.fixture
async def relay(make_app):
    redis = fakeredis.FakeAsyncRedis()
    app = make_app(guarded_settings(), redis=redis)
    async with serve(app) as c:
        c.app, c.redis = app, redis
        c.fake = app.state.gateway.providers["fake"]
        yield c


def ask(text, **kw):
    return {"model": "echo", "messages": [{"role": "user", "content": text}], **kw}


async def stream_text(c, body):
    async with c.stream("POST", "/v1/chat/completions", json={**body, "stream": True}) as r:
        raw = "".join([part async for part in r.aiter_text()])
    chunks = [json.loads(line[6:]) for line in raw.splitlines() if line.startswith("data: {")]
    text = "".join((ch["choices"][0]["delta"].get("content") or "") for ch in chunks if ch["choices"])
    finish = [ch["choices"][0]["finish_reason"] for ch in chunks if ch["choices"] and ch["choices"][0]["finish_reason"]]
    return r, raw, text, finish


async def test_provider_sees_placeholders_client_gets_values(make_app):
    app = make_app(guarded_settings(restore=False))
    async with serve(app) as c:
        r = await c.post("/v1/chat/completions", json=ask(f"CPR {CPR}, mail {EMAIL}"))
    # The fake echoes what it received.
    assert r.json()["choices"][0]["message"]["content"] == "Echo: CPR [CPR_1], mail [EMAIL_1]"
    assert r.headers["x-relay-pii-masked"] == "2"


async def test_echo_is_restored(relay):
    r = await relay.post("/v1/chat/completions", json=ask(f"CPR {CPR}, kort {CARD}"))
    assert r.json()["choices"][0]["message"]["content"] == f"Echo: CPR {CPR}, kort {CARD}"
    _, raw, text, finish = await stream_text(relay, ask(f"CPR {CPR}, kort {CARD}"))
    assert text == f"Echo: CPR {CPR}, kort {CARD}" and finish == ["stop"]


async def test_real_adapter_payload_is_masked(make_app):
    app = make_app(guarded_settings())
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(f"{ANTHROPIC}/v1/messages").mock(return_value=httpx.Response(
            200, content=anthropic_sse(anthropic_text_events("Noteret: [TELEFON_1]")),
            headers={"content-type": "text/event-stream"}))
        async with serve(app) as c:
            r, raw, text, _ = await stream_text(c, {"model": "smart", "messages": [
                {"role": "user", "content": f"Mit nummer er {PHONE}, CPR {CPR}"}]})
    sent = route.calls.last.request.content.decode()
    assert "23 45 67 89" not in sent and CPR not in sent and "[TELEFON_1]" in sent and "[CPR_1]" in sent
    assert text == f"Noteret: {PHONE}"


async def test_block_through_api(relay):
    relay.fake.config.options["reply"] = "Hans CPR-nummer er 010203-4321."
    r = await relay.post("/v1/chat/completions", json=ask("Hvad er hans CPR?"))
    assert r.json()["choices"][0]["finish_reason"] == "content_filter"
    assert r.headers["x-relay-guardrail"] == "block:pii_leak"
    r, raw, text, finish = await stream_text(relay, ask("Hvad er hans CPR?"))
    assert "4321" not in raw and finish == ["content_filter"]
    assert GuardrailsConfig().block_message in text


async def test_mask_rule_through_api(relay):
    relay.fake.config.options["reply"] = "Skriv til support@firma.example"
    r = await relay.post("/v1/chat/completions", json=ask("Hvem skal jeg skrive til?"))
    assert r.json()["choices"][0]["message"]["content"] == "Skriv til [EMAIL]"
    _, raw, text, _ = await stream_text(relay, ask("Hvem skal jeg skrive til igen?"))
    assert text == "Skriv til [EMAIL]" and "support@firma" not in raw


async def test_cache_holds_masked_answer_and_each_client_gets_own_values(relay):
    r1 = await relay.post("/v1/chat/completions", json=ask("Send kvittering til anna@example.dk"))
    await relay.app.state.pipeline.drain()
    r2 = await relay.post("/v1/chat/completions", json=ask("Send kvittering til bo@example.dk"))
    assert r1.headers["x-relay-cache"] == "miss" and r2.headers["x-relay-cache"] == "exact"
    assert r2.json()["choices"][0]["message"]["content"] == "Echo: Send kvittering til bo@example.dk"
    assert relay.fake.calls == 1
    dump = b""
    for key in await relay.redis.keys("*"):
        dump += key + (await relay.redis.dump(key) or b"")
    assert b"anna@example" not in dump and b"bo@example" not in dump


async def test_call_log_holds_only_masked_prompt_and_redacted_errors(relay):
    await relay.post("/v1/chat/completions", json=ask(f"Mit CPR er {CPR}"))
    relay.fake.config.options.update(fail_mode="error", error_status=400)
    await relay.post("/v1/chat/completions", json=ask("fejl"))
    relay.fake.config.options.update(fail_mode="none", reply="CPR 010203-4321")
    await relay.post("/v1/chat/completions", json=ask("lækker du?"))
    await relay.app.state.pipeline.drain()
    async with relay.app.state.db.session() as s:
        calls = (await s.scalars(select(Call).order_by(Call.id))).all()
    assert calls[0].prompt_masked == "Mit CPR er [CPR_1]"
    assert calls[1].status == "error"
    assert calls[2].guardrail == "block:pii_leak"
    rows = " ".join(f"{c.prompt_masked} {c.error}" for c in calls)
    assert CPR not in rows and "4321" not in rows


async def test_guardrails_off_logs_no_prompt(make_app):
    app = make_app(make_settings())
    async with serve(app) as c:
        r = await c.post("/v1/chat/completions", json=ask(f"Mit CPR er {CPR}"))
        await app.state.pipeline.drain()
        async with app.state.db.session() as s:
            (call,) = (await s.scalars(select(Call))).all()
    assert "x-relay-pii-masked" not in r.headers and call.prompt_masked is None


async def test_old_database_gets_new_columns(tmp_path):
    from sqlalchemy import text
    db = Database("sqlite+aiosqlite:///" + (tmp_path / "old.db").as_posix())
    async with db.engine.begin() as conn:
        await conn.execute(text("CREATE TABLE calls (id INTEGER PRIMARY KEY, ts DATETIME, team_id INTEGER, "
                                "key_id INTEGER, model VARCHAR(200), provider VARCHAR(100), upstream_model VARCHAR(200), "
                                "prompt_tokens INTEGER, completion_tokens INTEGER, cost_dkk FLOAT, latency_ms FLOAT, "
                                "cache_hit BOOLEAN, stream BOOLEAN, attempts INTEGER, status VARCHAR(16), "
                                "error VARCHAR(300))"))
    await db.init()
    async with db.engine.begin() as conn:
        cols = {r[1] for r in (await conn.execute(text("PRAGMA table_info(calls)"))).all()}
    await db.close()
    assert {"prompt_masked", "guardrail"} <= cols


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/embeddings"])
@pytest.mark.parametrize("body", [b'{"model": ', '{"model": "på"}'.encode("latin-1")])
async def test_unreadable_body_is_a_400(client, path, body):
    r = await client.post(path, content=body, headers={"content-type": "application/json"})
    assert r.status_code == 400 and "UTF-8" in r.json()["error"]["message"]

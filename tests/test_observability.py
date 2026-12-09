"""Phase 7: Prometheus metrics, OpenTelemetry traces and the admin UI."""

from __future__ import annotations

import httpx
import pytest
import respx
from opentelemetry import trace
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client.parser import text_string_to_metric_families

from relay.observability.tracing import instrument_app
from tests.conftest import ANTHROPIC, anthropic_sse, anthropic_text_events, make_settings, serve
from tests.test_tenancy import admin_env, new_team, tenancy  # noqa: F401  (fixtures)

EXPORTER = InMemorySpanExporter()


@pytest.fixture(scope="module", autouse=True)
def tracer_provider():
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    provider.add_span_processor(SimpleSpanProcessor(EXPORTER))
    yield


def samples(text: str) -> dict[tuple, float]:
    out = {}
    for fam in text_string_to_metric_families(text):
        for s in fam.samples:
            out[(s.name, tuple(sorted(s.labels.items())))] = s.value
    return out


def value(metrics: dict, name: str, **labels) -> float:
    """Sum of every sample of `name` whose labels include `labels`."""
    return sum(v for (n, lab), v in metrics.items()
               if n == name and all(dict(lab).get(k) == str(want) for k, want in labels.items()))


def ask(text="hej", model="echo", **kw):
    return {"model": model, "messages": [{"role": "user", "content": text}], **kw}


async def scrape(c) -> dict:
    r = await c.get("/metrics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    return samples(r.text)


async def test_requests_tokens_latency_and_cache(make_app):
    app = make_app(make_settings())
    async with serve(app) as c:
        await c.post("/v1/chat/completions", json=ask("et to tre"))
        await app.state.pipeline.drain()
        await c.post("/v1/chat/completions", json=ask("et to tre"))   # exact cache hit
        await c.post("/v1/chat/completions", json=ask("stream", stream=True))
        await app.state.pipeline.drain()
        m = await scrape(c)
    assert value(m, "relay_requests_total", model="echo", provider="fake", status="ok", cache="miss") == 2
    assert value(m, "relay_requests_total", model="echo", status="ok", cache="hit") == 1
    assert value(m, "relay_cache_lookups_total", result="exact") == 1
    assert value(m, "relay_cache_lookups_total", result="miss") == 2
    assert value(m, "relay_tokens_total", type="completion", provider="fake") > 0
    assert value(m, "relay_request_duration_seconds_count", model="echo") == 3
    assert value(m, "relay_request_duration_seconds_count", model="echo", stream="true") == 1
    assert value(m, "relay_upstream_attempts_total", provider="fake", outcome="ok") == 2


async def test_breaker_state_and_failed_attempts(make_app):
    settings = make_settings(reliability={"max_attempts": 1, "breaker_failure_threshold": 2, "breaker_reset_s": 60,
                                          "base_delay_s": 0.001, "max_delay_s": 0.001})
    settings.providers["fake"].options.update(fail_mode="error", error_status=503)
    app = make_app(settings)
    async with serve(app) as c:
        m = await scrape(c)
        assert value(m, "relay_circuit_breaker_state", provider="fake") == 0
        for _ in range(3):
            await c.post("/v1/chat/completions", json=ask())
        m = await scrape(c)
    assert value(m, "relay_circuit_breaker_state", provider="fake") == 2
    assert value(m, "relay_upstream_attempts_total", provider="fake", outcome="error:http") == 2
    assert value(m, "relay_upstream_attempts_total", provider="fake", outcome="skipped:circuit_open") == 1
    assert value(m, "relay_requests_total", status="error") == 3


async def test_rejections_and_cost_per_team(tenancy):  # noqa: F811
    _, headers, _ = await new_team(tenancy, name="web", budget=0.5)
    for _ in range(4):   # each call costs 0.30 DKK; rpm is 3
        await tenancy.post("/v1/chat/completions", json=ask(), headers=headers)
    m = await scrape(tenancy)
    assert value(m, "relay_requests_total", team="web", status="ok") == 2
    assert value(m, "relay_requests_total", team="web", status="over_budget") == 1
    assert value(m, "relay_requests_total", team="web", status="rate_limited") == 1
    assert value(m, "relay_cost_dkk_total", team="web") == pytest.approx(0.6)


async def test_guardrail_metrics(make_app):
    settings = make_settings(guardrails={"output_rules": [{"name": "pii_leak", "entities": ["cpr"]}]})
    app = make_app(settings)
    async with serve(app) as c:
        await c.post("/v1/chat/completions", json=ask("CPR 120385-1234, mail a@example.dk, igen 1203851234"))
        app.state.gateway.providers["fake"].config.options["reply"] = "CPR 010203-4321"
        await c.post("/v1/chat/completions", json=ask("noget andet"))
        m = await scrape(c)
    assert value(m, "relay_pii_masked_total", kind="cpr") == 1     # the same number twice
    assert value(m, "relay_pii_masked_total", kind="email") == 1
    assert value(m, "relay_guardrail_events_total", action="block", rule="pii_leak") == 1


async def test_trace_covers_the_chain(make_app):
    settings = make_settings(guardrails={})
    app = make_app(settings)
    instrument_app(app)
    EXPORTER.clear()
    HTTPXClientInstrumentor().instrument()
    try:
        with respx.mock() as mock:
            mock.post(f"{ANTHROPIC}/v1/messages").mock(side_effect=[
                httpx.Response(529, json={"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}),
                httpx.Response(200, content=anthropic_sse(anthropic_text_events("Hej")),
                               headers={"content-type": "text/event-stream"}),
            ])
            async with serve(app) as c:
                r = await c.post("/v1/chat/completions", json=ask("CPR 120385-1234", model="smart", stream=True))
                await r.aread()
                await app.state.pipeline.drain()
    finally:
        HTTPXClientInstrumentor().uninstrument()
    spans = EXPORTER.get_finished_spans()
    trace_id = r.headers["x-relay-trace-id"]
    mine = [s for s in spans if format(s.context.trace_id, "032x") == trace_id]
    names = [s.name for s in mine]
    for expected in ("relay.guardrails.mask", "relay.admit", "relay.cache.lookup", "relay.upstream"):
        assert expected in names, names
    upstream = [s for s in mine if s.name == "relay.upstream"]
    assert [s.attributes["relay.outcome"] for s in upstream] == ["error:http", "ok"]
    assert all(s.attributes["relay.provider"] == "anthropic" for s in upstream)
    assert any(s.attributes.get("relay.pii_masked") == 1 for s in mine if s.name == "relay.guardrails.mask")
    outgoing = [s for s in mine if s.kind == trace.SpanKind.CLIENT]
    assert len(outgoing) == 2   # one HTTP call per attempt, children of the request's trace
    assert any(s.kind == trace.SpanKind.SERVER for s in mine)
    # no prompt text in any attribute
    assert all("120385" not in str(v) for s in mine for v in (s.attributes or {}).values())


async def test_admin_ui_is_served(make_app):
    app = make_app(make_settings())
    async with serve(app) as c:
        r = await c.get("/admin/ui")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "/admin/teams" in r.text and "/admin/calls" in r.text

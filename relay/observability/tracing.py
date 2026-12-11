"""OpenTelemetry traces for the whole chain: HTTP request -> guardrails ->
admission -> smart routing -> cache -> each provider attempt (with the
outgoing HTTP call) -> output guardrails.

Tracing is on when OTEL_EXPORTER_OTLP_ENDPOINT is set (docker compose sends
to Jaeger). Without it the spans below are no-ops and cost next to nothing.
Spans carry model, provider and counts, never prompt text.
"""

from __future__ import annotations

import logging
import os

from opentelemetry import trace

log = logging.getLogger("relay.tracing")
tracer = trace.get_tracer("relay")
_configured = False


def setup_tracing(app) -> bool:
    """Install the exporter (once per process) and instrument the app and httpx."""
    global _configured
    if not os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return False
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    if not _configured:
        provider = TracerProvider(resource=Resource.create(
            {"service.name": os.environ.get("OTEL_SERVICE_NAME", "relay")}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        trace.set_tracer_provider(provider)
        HTTPXClientInstrumentor().instrument()
        _configured = True
    instrument_app(app)
    log.info("tracing to %s", os.environ["OTEL_EXPORTER_OTLP_ENDPOINT"])
    return True


def instrument_app(app) -> None:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    # No span per ASGI send/receive: a stream would get one per chunk.
    FastAPIInstrumentor.instrument_app(app, excluded_urls="metrics,healthz,admin/ui",
                                       exclude_spans=["receive", "send"])


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None

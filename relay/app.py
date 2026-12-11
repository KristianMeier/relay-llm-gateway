"""FastAPI application factory. Run with: uv run uvicorn relay.app:app"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import redis.asyncio as aioredis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from relay.api import admin, chat, embeddings, learn, models
from relay.auth.budgets import Budgets
from relay.cache.embeddings import Embedder, FastEmbedder
from relay.cache.exact import ExactCache
from relay.cache.semantic import SemanticCache
from relay.cache.service import CacheService
from relay.routing.smart_router import LocalModel, SmartRouter
from relay.auth.keys import KeyStore
from relay.config import Settings
from relay.db import Database
from relay.errors import BadRequest, RelayError
from relay.gateway import Gateway
from relay.guardrails.service import Guardrails
from relay.limits.token_bucket import TokenBucketLimiter
from relay.observability.calllog import CallLog
from relay.observability.cost import Pricing
from relay.observability.metrics import Metrics
from relay.observability.tracing import setup_tracing
from relay.pipeline import Pipeline

log = logging.getLogger("relay")


def redis_client(url: str):
    """Short timeouts and no client-side retries: if Redis is down the limiter
    and budget checks fail over quickly instead of stalling every request.

    When every connection is busy, wait briefly for a free one. The default
    pool raises at once, which made the rate limiter fail open under load."""
    pool = aioredis.BlockingConnectionPool.from_url(
        url, max_connections=100, timeout=0.5, socket_timeout=0.5, socket_connect_timeout=0.5,
        retry=Retry(NoBackoff(), retries=0))
    return aioredis.Redis(connection_pool=pool)


def _smart_router(settings: Settings, gateway: Gateway, embedder: Embedder | None) -> SmartRouter | None:
    sr = settings.smart_routing
    if sr is None:
        return None
    model = None
    if sr.classifier == "local":
        if Path(sr.local_model_path).exists():
            model = LocalModel.load(sr.local_model_path)
            embedder = embedder or FastEmbedder.shared(model.embedding_model, settings.cache.embedding_cache_dir)
        else:
            log.warning("no local classifier at %s: '%s' routes everything to %s",
                        sr.local_model_path, sr.alias, sr.on_error)
    return SmartRouter(sr, gateway, embedder, model)


def create_app(
    settings: Settings | None = None,
    *,
    gateway: Gateway | None = None,
    redis=None,
    db: Database | None = None,
    embedder: Embedder | None = None,
) -> FastAPI:
    load_dotenv()
    settings = settings or Settings.load()
    gateway = gateway or Gateway(settings)
    redis = redis if redis is not None else redis_client(settings.redis_url)
    db = db or Database(settings.database_url)
    keys = KeyStore(db, default_rpm=settings.auth.default_rpm, default_tpm=settings.auth.default_tpm)
    pipeline = Pipeline(
        settings, keys, TokenBucketLimiter(redis),
        Budgets(redis, db, warn_ratio=settings.auth.budget_warn_ratio),
        Pricing(settings), CallLog(db),
    )
    cc = settings.cache
    semantic = None
    if any(a.semantic_cache for a in settings.aliases.values()):
        embedder = embedder or FastEmbedder.shared(cc.embedding_model, cc.embedding_cache_dir)
        semantic = SemanticCache(redis, embedder, threshold=cc.semantic_threshold, ttl_s=cc.semantic_ttl_s,
                                 max_entries=cc.semantic_max_entries)
    cache = CacheService(settings, ExactCache(redis, cc.exact_ttl_s), semantic)
    router = _smart_router(settings, gateway, embedder)
    metrics = Metrics(gateway)
    pipeline.metrics = metrics
    gateway.router.observer = metrics.attempt
    guardrails = Guardrails(settings.guardrails) if settings.guardrails and settings.guardrails.enabled else None
    if guardrails is not None:
        pipeline.redact = guardrails.redact

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await db.init()
        for emb in {getattr(semantic, "embedder", None), getattr(router, "embedder", None)}:
            if isinstance(emb, FastEmbedder):
                pipeline.background(asyncio.to_thread(emb.embed_sync, ["warm-up"]))  # load the model
        yield
        await pipeline.drain()
        await pipeline.calllog.stop()
        await gateway.aclose()
        await db.close()

    app = FastAPI(title="relay", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.gateway = gateway
    app.state.pipeline = pipeline
    app.state.keys = keys
    app.state.db = db
    app.state.redis = redis
    app.state.cache = cache
    app.state.router = router
    app.state.guardrails = guardrails
    app.state.metrics = metrics
    setup_tracing(app)

    @app.exception_handler(RelayError)
    async def relay_error(_: Request, exc: RelayError):
        if exc.status_code >= 500:
            log.warning("request failed: %s", exc.message)
        headers = {}
        if getattr(exc, "retry_after", None):
            headers["retry-after"] = f"{exc.retry_after:.3f}"
        return JSONResponse(exc.to_dict(), status_code=exc.status_code, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        err = BadRequest(str(exc.errors()))
        return JSONResponse(err.to_dict(), status_code=400)

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics():
        return Response(generate_latest(metrics.registry), media_type=CONTENT_TYPE_LATEST)

    app.include_router(chat.router)
    app.include_router(models.router)
    app.include_router(embeddings.router)
    app.include_router(admin.router)
    if settings.learn is not None:
        app.include_router(learn.router)
    return app


def __getattr__(name: str):
    # `relay.app:app` builds the app lazily so importing this module in tests
    # doesn't require a relay.yaml in the working directory.
    if name == "app":
        return create_app()
    raise AttributeError(name)

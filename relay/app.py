"""FastAPI application factory. Run with: uv run uvicorn relay.app:app"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from relay.api import admin, chat, models
from relay.config import Settings
from relay.errors import BadRequest, RelayError
from relay.gateway import Gateway

log = logging.getLogger("relay")


def create_app(settings: Settings | None = None, *, gateway: Gateway | None = None) -> FastAPI:
    load_dotenv()
    settings = settings or Settings.load()
    gateway = gateway or Gateway(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        await gateway.aclose()

    app = FastAPI(title="relay", version="0.1.0", lifespan=lifespan)
    app.state.gateway = gateway

    @app.exception_handler(RelayError)
    async def relay_error(_: Request, exc: RelayError):
        if exc.status_code >= 500:
            log.warning("request failed: %s", exc.message)
        return JSONResponse(exc.to_dict(), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError):
        err = BadRequest(str(exc.errors()))
        return JSONResponse(err.to_dict(), status_code=400)

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    app.include_router(chat.router)
    app.include_router(models.router)
    app.include_router(admin.router)
    return app


def __getattr__(name: str):
    # `relay.app:app` builds the app lazily so importing this module in tests
    # doesn't require a relay.yaml in the working directory.
    if name == "app":
        return create_app()
    raise AttributeError(name)

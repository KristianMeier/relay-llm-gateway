"""Admin endpoints. Protected by RELAY_ADMIN_KEY (Bearer) when it is set."""

from __future__ import annotations

import os
import secrets

from fastapi import APIRouter, Depends, Request

from relay.errors import BadRequest, ModelNotFound, RelayError

router = APIRouter(prefix="/admin")


class Unauthorized(RelayError):
    status_code = 401
    error_type = "authentication_error"


def require_admin(request: Request) -> None:
    expected = os.environ.get("RELAY_ADMIN_KEY")
    if not expected:
        return
    given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not secrets.compare_digest(given, expected):
        raise Unauthorized("Admin key required")


@router.get("/health", dependencies=[Depends(require_admin)])
async def health(request: Request):
    gw = request.app.state.gateway
    return {"providers": {name: b.snapshot() for name, b in gw.breakers.items()}}


@router.post("/breakers/{name}/reset", dependencies=[Depends(require_admin)])
async def reset_breaker(name: str, request: Request):
    gw = request.app.state.gateway
    if name not in gw.breakers:
        raise ModelNotFound(f"Unknown provider '{name}'")
    gw.breakers[name].record_success()
    return gw.breakers[name].snapshot()


FAKE_OPTIONS = {"latency_ms", "chunk_delay_ms", "reply", "fail_mode", "failure_rate", "error_status",
                "cut_after_chunks"}


@router.post("/providers/{name}/fake", dependencies=[Depends(require_admin)])
async def configure_fake(name: str, request: Request):
    """Change a fake provider's behaviour at runtime (failure simulator)."""
    gw = request.app.state.gateway
    provider = gw.providers.get(name)
    if provider is None or provider.config.type != "fake":
        raise ModelNotFound(f"'{name}' is not a fake provider")
    changes = await request.json()
    if not isinstance(changes, dict) or set(changes) - FAKE_OPTIONS:
        raise BadRequest(f"Allowed options: {sorted(FAKE_OPTIONS)}")
    provider.config.options.update(changes)
    return {"provider": name, "options": provider.config.options}

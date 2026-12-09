"""Admin endpoints. Protected by RELAY_ADMIN_KEY (Bearer) when it is set."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from relay.auth.budgets import month_key
from relay.auth.keys import Unauthorized
from relay.db import ApiKey, Call, Team
from relay.errors import BadRequest, ModelNotFound, RelayError
from relay.observability.calllog import model_breakdown, render_markdown, usage_report

router = APIRouter(prefix="/admin")
UI = Path(__file__).resolve().parent.parent / "static" / "admin.html"


class AdminDisabled(RelayError):
    status_code = 503
    error_type = "server_error"


def require_admin(request: Request) -> None:
    """Admin needs RELAY_ADMIN_KEY. Only in local dev mode (auth.required:
    false) and with no admin key set is it open."""
    expected = os.environ.get("RELAY_ADMIN_KEY")
    if not expected:
        if not request.app.state.settings.auth.required:
            return
        raise AdminDisabled("Admin API is disabled: set RELAY_ADMIN_KEY")
    given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not secrets.compare_digest(given, expected):
        raise Unauthorized("Admin key required")


@router.get("/ui", include_in_schema=False)
async def admin_ui():
    """The admin page itself is public; every call it makes needs the admin key."""
    return HTMLResponse(UI.read_text(encoding="utf-8"), headers={
        "cache-control": "no-store",
        "content-security-policy": "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'",
    })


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


# -- teams, keys, budgets, usage ---------------------------------------------


class NewTeam(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    monthly_budget_dkk: float = Field(ge=0)


class BudgetUpdate(BaseModel):
    monthly_budget_dkk: float = Field(ge=0)


class NewKey(BaseModel):
    user: str = Field(min_length=1, max_length=100)
    rpm: int | None = Field(default=None, gt=0)
    tpm: int | None = Field(default=None, gt=0)


def _team(t: Team) -> dict:
    return {"id": t.id, "name": t.name, "monthly_budget_dkk": t.monthly_budget_dkk}


@router.get("/teams", dependencies=[Depends(require_admin)])
async def list_teams(request: Request):
    async with request.app.state.db.session() as s:
        return [_team(t) for t in (await s.scalars(select(Team).order_by(Team.name))).all()]


@router.post("/teams", dependencies=[Depends(require_admin)], status_code=201)
async def create_team(new: NewTeam, request: Request):
    return _team(await request.app.state.keys.create_team(new.name, new.monthly_budget_dkk))


@router.put("/teams/{team_id}/budget", dependencies=[Depends(require_admin)])
async def set_budget(team_id: int, update: BudgetUpdate, request: Request):
    return _team(await request.app.state.keys.set_budget(team_id, update.monthly_budget_dkk))


@router.post("/teams/{team_id}/keys", dependencies=[Depends(require_admin)], status_code=201)
async def create_key(team_id: int, new: NewKey, request: Request):
    key, row = await request.app.state.keys.create_key(team_id, new.user, rpm=new.rpm, tpm=new.tpm)
    return {"id": row.id, "team_id": team_id, "user": row.user_name, "key": key,
            "note": "Store this key now. It is not shown again."}


@router.get("/keys", dependencies=[Depends(require_admin)])
async def list_keys(request: Request):
    async with request.app.state.db.session() as s:
        rows = (await s.execute(select(ApiKey, Team.name).join(Team, Team.id == ApiKey.team_id)
                                .order_by(ApiKey.id))).all()
    return [{"id": k.id, "team": team, "user": k.user_name, "prefix": k.key_prefix, "rpm": k.rpm_limit,
             "tpm": k.tpm_limit, "created_at": k.created_at.isoformat(), "revoked": k.revoked_at is not None}
            for k, team in rows]


@router.delete("/keys/{key_id}", dependencies=[Depends(require_admin)])
async def revoke_key(key_id: int, request: Request):
    await request.app.state.keys.revoke(key_id)
    return {"id": key_id, "revoked": True}


@router.get("/usage", dependencies=[Depends(require_admin)])
async def usage(request: Request, month: str | None = None, format: str = "json"):
    month = month or month_key()
    db = request.app.state.db
    await request.app.state.pipeline.drain()
    teams, models = await usage_report(db, month), await model_breakdown(db, month)
    if format == "markdown":
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(render_markdown(month, teams, models), media_type="text/markdown")
    return {"month": month, "teams": teams, "models": models}


@router.get("/calls", dependencies=[Depends(require_admin)])
async def recent_calls(request: Request, limit: int = 50):
    async with request.app.state.db.session() as s:
        rows = (await s.execute(select(Call, Team.name).join(Team, Team.id == Call.team_id, isouter=True)
                                .order_by(Call.id.desc()).limit(min(limit, 500)))).all()
    return [{"id": c.id, "ts": c.ts.isoformat(), "team": team, "model": c.model, "provider": c.provider,
             "upstream_model": c.upstream_model, "prompt_tokens": c.prompt_tokens,
             "completion_tokens": c.completion_tokens, "cost_dkk": round(c.cost_dkk, 6),
             "latency_ms": round(c.latency_ms, 1), "cache_hit": c.cache_hit, "stream": c.stream,
             "attempts": c.attempts, "status": c.status, "error": c.error, "guardrail": c.guardrail,
             "prompt_masked": c.prompt_masked} for c, team in rows]

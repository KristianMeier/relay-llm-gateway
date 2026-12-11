"""Endpoints behind the learning site (frontend/). Off unless the config has
a `learn:` section, which only deploy/relay.demo.yaml does.

The site runs in a browser, so it must not hold the admin key. These
endpoints need no key, and can therefore only touch the site's own two teams
and its two fake providers: nothing here reaches another team's data or a
provider that costs money.

Every call needs the header `x-relay-learn`. Browsers won't send a custom
header to another site without asking it first (CORS preflight), and relay
answers no to that, so other web pages can't press these buttons.
"""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy import bindparam, select, text

from relay.db import ApiKey, Call, Team
from relay.errors import BadRequest, ModelNotFound
from relay.routing.circuit_breaker import OPEN


def learn_config(request: Request):
    cfg = request.app.state.settings.learn
    if cfg is None:
        raise ModelNotFound("The learning site is not enabled")
    if "x-relay-learn" not in request.headers:
        raise BadRequest("Missing header x-relay-learn")
    return cfg


router = APIRouter(prefix="/learn", include_in_schema=False)
_team_lock = asyncio.Lock()   # the page asks for its keys in parallel

MODES = {"ok": "none", "down": "connection", "hang": "timeout"}


class SessionRequest(BaseModel):
    kind: Literal["main", "rate", "budget"]


class ModeRequest(BaseModel):
    mode: Literal["ok", "down", "hang"]


async def _team(request: Request, name: str, budget: float) -> Team:
    async with _team_lock:
        async with request.app.state.db.session() as s:
            team = await s.scalar(select(Team).where(Team.name == name))
        return team or await request.app.state.keys.create_team(name, budget)


@router.post("/session")
async def new_session(body: SessionRequest, request: Request, cfg=Depends(learn_config)):
    """A key for one of the site's demos."""
    if body.kind == "budget":
        team = await _team(request, cfg.budget_team, cfg.small_budget_dkk)
    else:
        team = await _team(request, cfg.team, cfg.team_budget_dkk)
    rpm = cfg.small_rpm if body.kind == "rate" else 600
    key, row = await request.app.state.keys.create_key(team.id, f"laeringsside-{body.kind}", rpm=rpm)
    return {"key": key, "team": team.name, "rpm": row.rpm_limit}


@router.get("/state")
async def state(request: Request, cfg=Depends(learn_config)):
    gw = request.app.state.gateway
    providers = {}
    for role, name in (("primary", cfg.primary), ("backup", cfg.backup)):
        breaker = gw.breakers[name]
        snap = breaker.snapshot()
        fail = gw.providers[name].config.options.get("fail_mode") or "none"
        wait = breaker.reset_timeout_s - (breaker.clock() - breaker.opened_at) if snap["state"] == OPEN else 0
        providers[role] = {"name": name, "mode": next((m for m, f in MODES.items() if f == fail), "ok"),
                           "breaker": snap["state"], "failures": snap["consecutive_failures"],
                           "threshold": breaker.failure_threshold, "retry_in_s": round(max(0, wait), 1)}
    team = await _team(request, cfg.budget_team, cfg.small_budget_dkk)
    spent = await request.app.state.pipeline.budgets.spent(team.id)
    return {"providers": providers, "rpm": cfg.small_rpm,
            "budget": {"spent_dkk": round(spent, 4), "budget_dkk": round(team.monthly_budget_dkk, 4),
                       "start_dkk": cfg.small_budget_dkk}}


@router.post("/providers/{role}")
async def set_mode(role: Literal["primary", "backup"], body: ModeRequest, request: Request,
                   cfg=Depends(learn_config)):
    name = cfg.primary if role == "primary" else cfg.backup
    provider = request.app.state.gateway.providers[name]
    if provider.config.type != "fake":
        raise BadRequest(f"'{name}' is not a fake provider")
    provider.config.options["fail_mode"] = MODES[body.mode]
    return await state(request, cfg)


@router.post("/budget/refill")
async def refill(request: Request, cfg=Depends(learn_config)):
    """Give the small team a fresh allowance on top of what it has spent."""
    team = await _team(request, cfg.budget_team, cfg.small_budget_dkk)
    spent = await request.app.state.pipeline.budgets.spent(team.id)
    await request.app.state.keys.set_budget(team.id, spent + cfg.small_budget_dkk)
    return await state(request, cfg)


# The page shows this SQL next to the rows, so it is the SQL that runs.
QUERIES = {
    "teams": "SELECT id, name, monthly_budget_dkk, created_at\nFROM teams\nWHERE id IN (:teams)\nORDER BY id",
    "api_keys": "SELECT id, team_id, user_name, key_prefix,\n       substr(key_hash, 1, 16) AS key_hash_start,\n       rpm_limit\n"
                "FROM api_keys\nWHERE team_id IN (:teams)\nORDER BY id DESC\nLIMIT 12",
    "calls": "SELECT id, ts, team_id, prompt_masked, provider, cost_dkk,\n"
             "       latency_ms, cache_hit, status, error, guardrail,\n"
             "       attempts, prompt_tokens, completion_tokens\n"
             "FROM calls\nWHERE team_id IN (:teams)\nORDER BY id DESC\nLIMIT 12",
}
TABLES = {"teams": Team, "api_keys": ApiKey, "calls": Call}


@router.get("/db")
async def database(request: Request, cfg=Depends(learn_config)):
    await request.app.state.pipeline.calllog.flush()   # rows are written in the background
    out = {}
    async with request.app.state.db.session() as s:
        ids = list(await s.scalars(select(Team.id).where(Team.name.in_([cfg.team, cfg.budget_team]))))
        for name, sql in QUERIES.items():
            shown = sql.replace(":teams", ", ".join(map(str, ids)) or "NULL")
            rows = await s.execute(text(sql.replace("(:teams)", ":teams")).bindparams(
                bindparam("teams", expanding=True)), {"teams": ids})
            out[name] = {
                "sql": shown,
                "columns": {c.name: str(c.type) for c in TABLES[name].__table__.columns},
                "rows": [{k: v if isinstance(v, (int, float, str, type(None))) else str(v) for k, v in r.items()}
                         for r in rows.mappings()],
            }
    return {"engine": request.app.state.db.engine.dialect.name, "tables": out}

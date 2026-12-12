"""Monthly budgets per team in DKK.

Spend for the current month is a Redis counter (`spend:<team>:<YYYY-MM>`)
that is incremented after every call. If the counter is missing (Redis was
restarted) it is rebuilt from the call log in the database, which is the source
of truth. If Redis is down, the check reads the database directly.

  >= warn_ratio (80 %)  the call goes through, the response carries a
                        warning header, and the first crossing is logged
  >= 100 %              the call is rejected with HTTP 402

Calls that are already running when the budget runs out are not stopped, so
a team can overshoot by the cost of its in-flight calls.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from redis.exceptions import RedisError
from sqlalchemy import func, select

from relay.auth.keys import Principal
from relay.db import Call, Database
from relay.errors import RelayError

log = logging.getLogger("relay.budgets")


class BudgetExceeded(RelayError):
    status_code = 402  # not 429: the OpenAI SDK would keep retrying a 429
    error_type = "insufficient_quota"


@dataclass
class BudgetStatus:
    spent_dkk: float
    budget_dkk: float | None
    warn_ratio: float

    @property
    def ratio(self) -> float:
        if not self.budget_dkk:
            return 0.0
        return self.spent_dkk / self.budget_dkk

    @property
    def warning(self) -> bool:
        return self.budget_dkk is not None and self.ratio >= self.warn_ratio

    def headers(self) -> dict:
        if self.budget_dkk is None:
            return {}
        h = {"x-relay-budget-used": f"{self.ratio:.4f}"}
        if self.warning:
            h["x-relay-budget-warning"] = (
                f"Team has used {self.ratio:.0%} of its monthly budget "
                f"({self.spent_dkk:.2f} of {self.budget_dkk:.2f} DKK)")
        return h


def month_key(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y-%m")


def month_start(month: str) -> datetime:
    return datetime.strptime(month + "-01", "%Y-%m-%d").replace(tzinfo=UTC)


def next_month_start(month: str) -> datetime:
    y, m = map(int, month.split("-"))
    return datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=UTC)


class Budgets:
    def __init__(self, redis, db: Database, *, warn_ratio: float = 0.8, now=lambda: datetime.now(UTC)):
        self.redis = redis
        self.db = db
        self.warn_ratio = warn_ratio
        self.now = now

    async def spent_from_db(self, team_id: int, month: str) -> float:
        async with self.db.session() as s:
            total = await s.scalar(
                select(func.coalesce(func.sum(Call.cost_dkk), 0.0)).where(
                    Call.team_id == team_id, Call.ts >= month_start(month), Call.ts < next_month_start(month)))
        return float(total or 0.0)

    async def spent(self, team_id: int) -> float:
        month = month_key(self.now())
        key = f"spend:{team_id}:{month}"
        try:
            value = await self.redis.get(key)
            if value is not None:
                return float(value)
            total = await self.spent_from_db(team_id, month)
            await self.redis.set(key, total, nx=True, ex=40 * 86400)
            return float(await self.redis.get(key) or total)
        except RedisError as exc:
            log.warning("budget counter unavailable, reading the database: %s", exc)
            return await self.spent_from_db(team_id, month)

    async def check(self, p: Principal) -> BudgetStatus:
        if p.team_id is None or p.budget_dkk is None:
            return BudgetStatus(0.0, None, self.warn_ratio)
        status = BudgetStatus(await self.spent(p.team_id), p.budget_dkk, self.warn_ratio)
        if status.spent_dkk >= p.budget_dkk:
            raise BudgetExceeded(
                f"Team '{p.team_name}' has used its monthly budget "
                f"({status.spent_dkk:.2f} of {p.budget_dkk:.2f} DKK)", code="budget_exceeded")
        return status

    async def add(self, p: Principal, cost_dkk: float) -> None:
        if p.team_id is None or cost_dkk <= 0:
            return
        month = month_key(self.now())
        key = f"spend:{p.team_id}:{month}"
        try:
            if not await self.redis.exists(key):
                await self.spent(p.team_id)  # seed from the database first
            total = float(await self.redis.incrbyfloat(key, cost_dkk))
            if p.budget_dkk and total >= p.budget_dkk * self.warn_ratio:
                if await self.redis.set(f"budget-warned:{p.team_id}:{month}", 1, nx=True, ex=40 * 86400):
                    log.warning("team %s passed %.0f%% of its monthly budget (%.2f of %.2f DKK)",
                                p.team_name, self.warn_ratio * 100, total, p.budget_dkk)
        except RedisError as exc:
            log.warning("budget counter unavailable on add: %s", exc)

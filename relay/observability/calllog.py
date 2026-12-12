"""Call log in the database, written in the background so it adds no latency,
and the usage report built from it."""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import case, func, select

from relay.auth.budgets import month_start, next_month_start
from relay.db import Call, Database, Team, utcnow

log = logging.getLogger("relay.calllog")


class CallLog:
    """One background writer drains a queue and inserts in batches. That
    keeps logging off the request path, gives one writer instead of one
    transaction per request, and retries if the database hiccups."""

    def __init__(self, db: Database, *, batch_size: int = 200, max_retries: int = 5):
        self.db = db
        self.batch_size = batch_size
        self.max_retries = max_retries
        self.queue: asyncio.Queue | None = None
        self._worker: asyncio.Task | None = None
        self.dropped = 0

    def record(self, **fields) -> None:
        fields.setdefault("ts", utcnow())
        if self.queue is None or self._worker is None or self._worker.done():
            self.queue = self.queue or asyncio.Queue()
            self._worker = asyncio.create_task(self._run())
        self.queue.put_nowait(fields)

    async def _run(self) -> None:
        assert self.queue is not None
        while True:
            batch = [await self.queue.get()]
            while len(batch) < self.batch_size:
                try:
                    batch.append(self.queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            try:
                await self._write(batch)
            finally:
                for _ in batch:
                    self.queue.task_done()

    async def _write(self, batch: list[dict]) -> None:
        for attempt in range(self.max_retries):
            try:
                async with self.db.session() as s:
                    s.add_all([Call(**f) for f in batch])
                    await s.commit()
                return
            except Exception:  # noqa: BLE001 - logging must never break a request
                log.warning("call log write failed (attempt %d/%d)", attempt + 1, self.max_retries, exc_info=True)
                await asyncio.sleep(0.05 * 2 ** attempt)
        self.dropped += len(batch)
        log.error("dropped %d call log rows after %d attempts", len(batch), self.max_retries)

    async def flush(self) -> None:
        if self.queue is not None and self._worker is not None and not self._worker.done():
            await self.queue.join()

    async def stop(self) -> None:
        await self.flush()
        if self._worker is not None:
            self._worker.cancel()


async def usage_report(db: Database, month: str) -> list[dict]:
    """Spend per team for one month (YYYY-MM)."""
    ok = case((Call.status == "ok", 1), else_=0)
    err = case((Call.status == "error", 1), else_=0)
    rejected = case((Call.status == "rejected", 1), else_=0)
    hit = case((Call.cache_hit.is_(True), 1), else_=0)
    stmt = (
        select(
            Team.name, Team.monthly_budget_dkk,
            func.count(Call.id), func.sum(ok), func.sum(err), func.sum(rejected), func.sum(hit),
            func.coalesce(func.sum(Call.prompt_tokens), 0), func.coalesce(func.sum(Call.completion_tokens), 0),
            func.coalesce(func.sum(Call.cost_dkk), 0.0), func.avg(Call.latency_ms),
        )
        .join(Call, (Call.team_id == Team.id) & (Call.ts >= month_start(month)) & (Call.ts < next_month_start(month)),
              isouter=True)
        .group_by(Team.id, Team.name, Team.monthly_budget_dkk)
        .order_by(func.coalesce(func.sum(Call.cost_dkk), 0.0).desc(), Team.name)
    )
    async with db.session() as s:
        rows = (await s.execute(stmt)).all()
    report = []
    for name, budget, n, n_ok, n_err, n_rej, n_hit, p_tok, c_tok, cost, lat in rows:
        report.append({
            "team": name, "requests": n or 0, "ok": n_ok or 0, "errors": n_err or 0, "rejected": n_rej or 0,
            "cache_hits": n_hit or 0, "prompt_tokens": int(p_tok), "completion_tokens": int(c_tok),
            "cost_dkk": round(float(cost), 4), "budget_dkk": budget,
            "budget_used": round(float(cost) / budget, 4) if budget else None,
            "avg_latency_ms": round(float(lat), 1) if lat is not None else None,
        })
    return report


async def model_breakdown(db: Database, month: str) -> list[dict]:
    stmt = (
        select(Team.name, Call.provider, Call.upstream_model, func.count(Call.id),
               func.coalesce(func.sum(Call.prompt_tokens + Call.completion_tokens), 0),
               func.coalesce(func.sum(Call.cost_dkk), 0.0))
        .join(Team, Team.id == Call.team_id)
        .where(Call.ts >= month_start(month), Call.ts < next_month_start(month), Call.status == "ok")
        .group_by(Team.name, Call.provider, Call.upstream_model)
        .order_by(Team.name, func.sum(Call.cost_dkk).desc())
    )
    async with db.session() as s:
        rows = (await s.execute(stmt)).all()
    return [{"team": t, "provider": p, "model": m, "requests": n, "tokens": int(tok), "cost_dkk": round(float(c), 4)}
            for t, p, m, n, tok, c in rows]


def render_markdown(month: str, teams: list[dict], models: list[dict]) -> str:
    lines = [f"# Forbrug pr. team, {month}", "",
             "| Team | Kald | OK | Fejl | Afvist | Prompt-tokens | Svar-tokens | Pris (kr.) | Budget (kr.) | Brugt | Gns. latency (ms) |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in teams:
        used = f"{r['budget_used']:.0%}" if r["budget_used"] is not None else "–"
        lat = f"{r['avg_latency_ms']:.0f}" if r["avg_latency_ms"] is not None else "–"
        lines.append(f"| {r['team']} | {r['requests']} | {r['ok']} | {r['errors']} | {r['rejected']} | "
                     f"{r['prompt_tokens']:,} | {r['completion_tokens']:,} | {r['cost_dkk']:.2f} | "
                     f"{r['budget_dkk']:.2f} | {used} | {lat} |")
    lines += ["", "## Pr. model", "", "| Team | Udbyder | Model | Kald | Tokens | Pris (kr.) |",
              "|---|---|---|---:|---:|---:|"]
    lines += [f"| {r['team']} | {r['provider']} | {r['model']} | {r['requests']} | {r['tokens']:,} | "
              f"{r['cost_dkk']:.2f} |" for r in models]
    return "\n".join(lines) + "\n"

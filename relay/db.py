"""Database schema: teams, API keys and the call log.

SQLite by default: one file in data/, so the data follows the project folder.
Postgres works too (DATABASE_URL=postgresql+asyncpg://...), for a server
where several relay instances share a database.

The call log never holds answers, and prompts only in masked form
(`prompt_masked`, written when guardrails are on): the rest is metadata
(model, tokens, price, latency, cache hit, status).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Team(Base):
    __tablename__ = "teams"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    monthly_budget_dkk: Mapped[float] = mapped_column(Float, default=1000.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    user_name: Mapped[str] = mapped_column(String(100))
    key_prefix: Mapped[str] = mapped_column(String(16))  # shown in the admin UI, not secret
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    rpm_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tpm_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Call(Base):
    __tablename__ = "calls"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    team_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    key_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model: Mapped[str] = mapped_column(String(200))           # what the client asked for
    provider: Mapped[str | None] = mapped_column(String(100), nullable=True)
    upstream_model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_dkk: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False)
    stream: Mapped[bool] = mapped_column(Boolean, default=False)
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="ok")  # ok | error | rejected
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    prompt_masked: Mapped[str | None] = mapped_column(Text, nullable=True)   # last user message, masked
    guardrail: Mapped[str | None] = mapped_column(String(100), nullable=True)  # e.g. "block:pii_leak"


def _add_missing_columns(conn) -> None:
    """create_all makes new tables but doesn't add columns to old ones: add
    nullable columns that a database from an earlier version lacks."""
    have = {c["name"] for c in inspect(conn).get_columns(Call.__tablename__)}
    for col in Call.__table__.columns:
        if col.name not in have and col.nullable:
            conn.execute(text(f"ALTER TABLE {Call.__tablename__} ADD COLUMN {col.name} "
                              f"{col.type.compile(conn.dialect)}"))


class Database:
    def __init__(self, url: str):
        self.engine = create_async_engine(url, pool_pre_ping=True)
        # SQLite's default journal is kept (not WAL): WAL leaves the newest rows
        # in a second file, so copying or committing relay.db would miss them.
        path = self.engine.url.database if self.engine.dialect.name == "sqlite" else None
        if path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.session: async_sessionmaker[AsyncSession] = async_sessionmaker(self.engine, expire_on_commit=False)

    async def init(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.run_sync(_add_missing_columns)

    async def close(self) -> None:
        await self.engine.dispose()

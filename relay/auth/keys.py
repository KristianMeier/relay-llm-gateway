"""API keys per team and user.

Keys are random 256-bit tokens (`rk-...`). The database stores only an
HMAC-SHA256 of the key (with an optional server-side pepper from
RELAY_KEY_PEPPER), plus a short prefix for display. A fast keyed hash is the
right tool here: the keys are high-entropy, so slow password hashing would
add latency to every request without adding security.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass

from fastapi import Request
from sqlalchemy import select

from relay.db import ApiKey, Database, Team, utcnow
from relay.errors import BadRequest, RelayError

KEY_PREFIX = "rk-"


class Unauthorized(RelayError):
    status_code = 401
    error_type = "authentication_error"


@dataclass(frozen=True)
class Principal:
    key_id: int | None
    team_id: int | None
    team_name: str
    user: str
    rpm: int
    tpm: int
    budget_dkk: float | None


ANONYMOUS = Principal(None, None, "anonymous", "anonymous", rpm=0, tpm=0, budget_dkk=None)


def generate_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str, pepper: str | None = None) -> str:
    pepper = pepper if pepper is not None else os.environ.get("RELAY_KEY_PEPPER", "")
    return hmac.new(pepper.encode(), key.encode(), hashlib.sha256).hexdigest()


def bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip() or None
    return request.headers.get("x-api-key")


class KeyStore:
    def __init__(self, db: Database, *, default_rpm: int, default_tpm: int, cache_ttl_s: float = 30.0):
        self.db = db
        self.default_rpm = default_rpm
        self.default_tpm = default_tpm
        self.cache_ttl_s = cache_ttl_s
        self._cache: dict[str, tuple[float, Principal | None]] = {}

    # -- admin ------------------------------------------------------------------

    async def create_team(self, name: str, monthly_budget_dkk: float) -> Team:
        async with self.db.session() as s:
            if await s.scalar(select(Team).where(Team.name == name)):
                raise BadRequest(f"Team '{name}' already exists")
            team = Team(name=name, monthly_budget_dkk=monthly_budget_dkk)
            s.add(team)
            await s.commit()
            return team

    async def set_budget(self, team_id: int, monthly_budget_dkk: float) -> Team:
        async with self.db.session() as s:
            team = await s.get(Team, team_id)
            if team is None:
                raise BadRequest(f"No team {team_id}")
            team.monthly_budget_dkk = monthly_budget_dkk
            await s.commit()
        self._cache.clear()
        return team

    async def create_key(self, team_id: int, user: str, *, rpm: int | None = None,
                         tpm: int | None = None) -> tuple[str, ApiKey]:
        """Returns (plaintext key, row). The plaintext is shown once, never stored."""
        key = generate_key()
        async with self.db.session() as s:
            if await s.get(Team, team_id) is None:
                raise BadRequest(f"No team {team_id}")
            row = ApiKey(team_id=team_id, user_name=user, key_prefix=key[:10], key_hash=hash_key(key),
                         rpm_limit=rpm, tpm_limit=tpm)
            s.add(row)
            await s.commit()
            return key, row

    async def revoke(self, key_id: int) -> None:
        async with self.db.session() as s:
            row = await s.get(ApiKey, key_id)
            if row is None:
                raise BadRequest(f"No key {key_id}")
            row.revoked_at = utcnow()
            await s.commit()
        self._cache.clear()

    # -- request path -----------------------------------------------------------

    async def authenticate(self, raw_key: str | None) -> Principal:
        if not raw_key:
            raise Unauthorized("Missing API key (Authorization: Bearer rk-...)", code="missing_api_key")
        digest = hash_key(raw_key)
        hit = self._cache.get(digest)
        if hit and time.monotonic() - hit[0] < self.cache_ttl_s:
            principal = hit[1]
        else:
            principal = await self._lookup(digest)
            self._cache[digest] = (time.monotonic(), principal)
        if principal is None:
            raise Unauthorized("Invalid API key", code="invalid_api_key")
        return principal

    async def _lookup(self, digest: str) -> Principal | None:
        async with self.db.session() as s:
            row = (await s.execute(
                select(ApiKey, Team).join(Team, Team.id == ApiKey.team_id).where(ApiKey.key_hash == digest)
            )).first()
        if row is None:
            return None
        key, team = row
        if key.revoked_at is not None:
            return None
        return Principal(
            key_id=key.id, team_id=team.id, team_name=team.name, user=key.user_name,
            rpm=key.rpm_limit or self.default_rpm, tpm=key.tpm_limit or self.default_tpm,
            budget_dkk=team.monthly_budget_dkk,
        )

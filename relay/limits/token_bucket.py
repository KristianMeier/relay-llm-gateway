"""Token buckets in Redis: requests per minute and tokens per minute per key.

Both buckets are checked and debited in one Lua script, so concurrent
gateway instances can't race each other. Each bucket holds up to its
per-minute limit and refills continuously (limit/60 per second).

Tokens: the prompt size is estimated up front (chars/4) and debited when the
request is admitted; the real total is settled afterwards (`settle`), which
can push the bucket below zero. A negative bucket blocks new requests until
it has refilled, so a key can overshoot its TPM by at most one request.

If Redis is unreachable the limiter fails open (and logs it): an outage of
the rate limiter should not take the whole gateway down.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass

from redis.exceptions import RedisError

from relay.errors import RelayError

log = logging.getLogger("relay.limits")

# KEYS: request bucket, token bucket
# ARGV: rpm, tpm, now_ms, request_cost, token_cost
ACQUIRE = """
local function refill(key, cap, now)
  local d = redis.call('HMGET', key, 't', 'ts')
  local tokens = tonumber(d[1])
  local ts = tonumber(d[2])
  if tokens == nil then tokens = cap; ts = now end
  tokens = math.min(cap, tokens + (now - ts) / 1000.0 * cap / 60.0)
  return tokens
end
local rpm = tonumber(ARGV[1]); local tpm = tonumber(ARGV[2]); local now = tonumber(ARGV[3])
local rcost = tonumber(ARGV[4]); local tcost = tonumber(ARGV[5])
local r = refill(KEYS[1], rpm, now)
local t = refill(KEYS[2], tpm, now)
local ok = 1
local wait = 0
if r < rcost then ok = 0; wait = math.max(wait, (rcost - r) * 60.0 / rpm) end
-- the token bucket only has to be positive: the estimate is rough anyway
if t <= 0 then ok = 0; wait = math.max(wait, -t * 60.0 / tpm + 0.001) end
if ok == 1 then r = r - rcost; t = t - tcost end
redis.call('HSET', KEYS[1], 't', r, 'ts', now)
redis.call('HSET', KEYS[2], 't', t, 'ts', now)
redis.call('PEXPIRE', KEYS[1], 120000)
redis.call('PEXPIRE', KEYS[2], 120000)
return {ok, tostring(r), tostring(t), tostring(wait)}
"""

# KEYS: token bucket. ARGV: tpm, now_ms, delta (may be negative = refund)
SETTLE = """
local d = redis.call('HMGET', KEYS[1], 't', 'ts')
local cap = tonumber(ARGV[1]); local now = tonumber(ARGV[2])
local tokens = tonumber(d[1]); local ts = tonumber(d[2])
if tokens == nil then tokens = cap; ts = now end
tokens = math.min(cap, tokens + (now - ts) / 1000.0 * cap / 60.0) - tonumber(ARGV[3])
tokens = math.min(cap, tokens)
redis.call('HSET', KEYS[1], 't', tokens, 'ts', now)
redis.call('PEXPIRE', KEYS[1], 120000)
return tostring(tokens)
"""


class RateLimited(RelayError):
    status_code = 429
    error_type = "rate_limit_error"

    def __init__(self, message: str, retry_after: float):
        super().__init__(message, code="rate_limit_exceeded")
        self.retry_after = retry_after


@dataclass
class Admission:
    estimated_tokens: int
    remaining_requests: float
    remaining_tokens: float


def estimate_prompt_tokens(body: dict) -> int:
    chars = 0
    for m in body.get("messages") or []:
        c = m.get("content")
        if isinstance(c, str):
            chars += len(c)
        elif isinstance(c, list):
            chars += sum(len(p.get("text", "")) for p in c if isinstance(p, dict))
    return max(1, chars // 4)


class TokenBucketLimiter:
    def __init__(self, redis, *, clock: Callable[[], float] = time.time):
        self.redis = redis
        self.clock = clock
        self._acquire = redis.register_script(ACQUIRE)
        self._settle = redis.register_script(SETTLE)

    @staticmethod
    def _keys(key_id) -> list[str]:
        return [f"rl:{key_id}:req", f"rl:{key_id}:tok"]

    async def acquire(self, key_id, rpm: int, tpm: int, estimated_tokens: int) -> Admission:
        try:
            ok, r, t, wait = await self._acquire(
                keys=self._keys(key_id), args=[rpm, tpm, int(self.clock() * 1000), 1, estimated_tokens])
        except RedisError as exc:
            log.warning("rate limiter unavailable, failing open: %s", exc)
            return Admission(estimated_tokens, math.inf, math.inf)
        if int(ok) != 1:
            retry = max(0.001, float(wait))
            raise RateLimited(f"Rate limit reached ({rpm} requests/min, {tpm} tokens/min). "
                              f"Retry in {retry:.1f}s.", retry_after=retry)
        return Admission(estimated_tokens, float(r), float(t))

    async def settle(self, key_id, tpm: int, actual_tokens: int, estimated_tokens: int) -> None:
        delta = actual_tokens - estimated_tokens
        if delta == 0:
            return
        try:
            await self._settle(keys=[self._keys(key_id)[1]], args=[tpm, int(self.clock() * 1000), delta])
        except RedisError as exc:
            log.warning("rate limiter unavailable on settle: %s", exc)

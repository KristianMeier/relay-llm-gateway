"""HTTP transport for provider calls that stays fast with many open requests.

httpcore's connection pool looks at every connection each time a request
starts or ends, so the cost per request grows with the number of requests in
flight. LLM answers take seconds, so a gateway has many in flight, and one
big pool made the gateway collapse in the phase 8 load test. Splitting the
connections over several small pools keeps each scan short.
"""

from __future__ import annotations

import itertools
import math

import httpx


class ShardedTransport(httpx.AsyncBaseTransport):
    """Round-robin over `shards` independent connection pools."""

    def __init__(self, max_connections: int, shards: int = 32):
        shards = max(1, min(shards, max_connections))
        per_shard = math.ceil(max_connections / shards)
        limits = httpx.Limits(max_connections=per_shard, max_keepalive_connections=per_shard)
        self.pools = [httpx.AsyncHTTPTransport(limits=limits) for _ in range(shards)]
        self._next = itertools.cycle(self.pools)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await next(self._next).handle_async_request(request)

    async def aclose(self) -> None:
        for pool in self.pools:
            await pool.aclose()

"""Exact cache: SHA-256 of the normalized request, response JSON in Redis
with a TTL.

Normalization keeps everything that can change the answer (model, messages,
tools, sampling and length settings, response format) and drops what can't
(stream, stream_options, user, metadata). Text is stripped and runs of
whitespace collapsed; keys are sorted. "Hej  verden " and "Hej verden" hit
the same entry; "Hej verden" and "hej verden" do not.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re

from redis.exceptions import RedisError

log = logging.getLogger("relay.cache")

ANSWER_FIELDS = (
    "model", "messages", "tools", "tool_choice", "parallel_tool_calls", "response_format",
    "temperature", "top_p", "max_tokens", "max_completion_tokens", "stop", "seed",
    "frequency_penalty", "presence_penalty", "logit_bias", "reasoning_effort",
)
_WS = re.compile(r"\s+")


def _norm_text(text: str) -> str:
    return _WS.sub(" ", text).strip()


def _norm_content(content):
    if isinstance(content, str):
        return _norm_text(content)
    if isinstance(content, list):
        return [{**p, "text": _norm_text(p["text"])} if p.get("type") == "text" and "text" in p else p
                for p in content]
    return content


def normalize(body: dict) -> str:
    req = {k: body[k] for k in ANSWER_FIELDS if body.get(k) is not None}
    if "max_completion_tokens" in req:  # two names for one setting
        req["max_tokens"] = req.pop("max_completion_tokens")
    req["messages"] = [{**m, "content": _norm_content(m.get("content"))} for m in body.get("messages") or []]
    return json.dumps(req, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def request_hash(body: dict) -> str:
    return hashlib.sha256(normalize(body).encode()).hexdigest()


class ExactCache:
    def __init__(self, redis, ttl_s: int):
        self.redis = redis
        self.ttl_s = ttl_s

    def _key(self, namespace: str, body: dict) -> str:
        return f"cache:exact:{namespace}:{request_hash(body)}"

    async def get(self, namespace: str, body: dict) -> dict | None:
        try:
            raw = await self.redis.get(self._key(namespace, body))
        except RedisError as exc:
            log.warning("exact cache unavailable: %s", exc)
            return None
        return json.loads(raw) if raw else None

    async def set(self, namespace: str, body: dict, completion: dict) -> None:
        try:
            await self.redis.set(self._key(namespace, body), json.dumps(completion), ex=self.ttl_s)
        except RedisError as exc:
            log.warning("exact cache unavailable: %s", exc)

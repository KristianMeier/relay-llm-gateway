"""The cache step of the pipeline: exact first, then semantic (for safe
aliases). Caches are per team: one team never gets another team's answers.

Clients can skip the cache with `Cache-Control: no-cache` (don't read) or
`no-store` (don't read or write).
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass

from relay.cache.exact import ExactCache
from relay.cache.semantic import SemanticCache
from relay.config import Settings
from relay.providers.base import chunk, new_completion_id

CACHEABLE_FINISH = {"stop", "tool_calls"}


@dataclass
class CacheHit:
    completion: dict
    kind: str  # exact | semantic
    score: float = 1.0


def single_turn_question(body: dict) -> tuple[str, str] | None:
    """(system prompt, user question) if the request is one plain-text user
    message (plus system messages) and has no tools; else None."""
    if body.get("tools"):
        return None
    system, user = [], []
    for m in body.get("messages") or []:
        content = m.get("content")
        if not isinstance(content, str):
            return None
        if m.get("role") in ("system", "developer"):
            system.append(content)
        elif m.get("role") == "user":
            user.append(content)
        else:
            return None
    if len(user) != 1 or not user[0].strip():
        return None
    return "\n".join(system), user[0].strip()


class CacheService:
    def __init__(self, settings: Settings, exact: ExactCache, semantic: SemanticCache | None):
        self.settings = settings
        self.exact = exact
        self.semantic = semantic

    @staticmethod
    def _team_ns(team_id) -> str:
        return str(team_id) if team_id is not None else "anon"

    def _semantic_ns(self, team_id, body: dict, system: str) -> str:
        knobs = {k: body.get(k) for k in ("temperature", "top_p", "max_tokens", "max_completion_tokens",
                                          "response_format", "stop", "seed")}
        digest = hashlib.sha256(json.dumps([system, knobs], sort_keys=True).encode()).hexdigest()[:16]
        return f"{self._team_ns(team_id)}:{body['model']}:{digest}"

    def _semantic_allowed(self, body: dict) -> bool:
        alias = self.settings.aliases.get(body.get("model", ""))
        return self.semantic is not None and alias is not None and alias.semantic_cache

    async def lookup(self, team_id, body: dict, cache_control: str = "") -> CacheHit | None:
        if "no-cache" in cache_control or "no-store" in cache_control:
            return None
        if self.settings.cache.exact_enabled:
            hit = await self.exact.get(self._team_ns(team_id), body)
            if hit:
                return CacheHit(hit, "exact")
        if self._semantic_allowed(body):
            q = single_turn_question(body)
            if q:
                hit = await self.semantic.lookup(self._semantic_ns(team_id, body, q[0]), q[1])
                if hit:
                    return CacheHit(hit.completion, "semantic", hit.score)
        return None

    async def store(self, team_id, body: dict, completion: dict, cache_control: str = "") -> None:
        if "no-store" in cache_control:
            return
        choices = completion.get("choices") or []
        if len(choices) != 1 or choices[0].get("finish_reason") not in CACHEABLE_FINISH:
            return
        if self.settings.cache.exact_enabled:
            await self.exact.set(self._team_ns(team_id), body, completion)
        if self._semantic_allowed(body):
            q = single_turn_question(body)
            if q:
                await self.semantic.store(self._semantic_ns(team_id, body, q[0]), q[1], completion)


# -- converting between streams and completions --------------------------------


def assemble(chunks: list[dict]) -> dict | None:
    """Rebuild a chat.completion from stream chunks (to cache a stream)."""
    content, finish, usage, cid, model, created = [], None, None, None, "", int(time.time())
    tools: dict[int, dict] = {}
    for c in chunks:
        cid = cid or c.get("id")
        model = c.get("model") or model
        created = c.get("created") or created
        usage = c.get("usage") or usage
        for choice in c.get("choices") or []:
            delta = choice.get("delta") or {}
            if delta.get("content"):
                content.append(delta["content"])
            for tc in delta.get("tool_calls") or []:
                slot = tools.setdefault(tc.get("index", 0), {"id": None, "type": "function",
                                                             "function": {"name": "", "arguments": ""}})
                slot["id"] = tc.get("id") or slot["id"]
                fn = tc.get("function") or {}
                slot["function"]["name"] += fn.get("name") or ""
                slot["function"]["arguments"] += fn.get("arguments") or ""
            finish = choice.get("finish_reason") or finish
    if finish is None:
        return None
    message: dict = {"role": "assistant", "content": "".join(content) if content or not tools else None}
    if tools:
        message["tool_calls"] = [tools[i] for i in sorted(tools)]
    return {"id": cid or new_completion_id(), "object": "chat.completion", "created": created, "model": model,
            "choices": [{"index": 0, "message": message, "finish_reason": finish, "logprobs": None}],
            "usage": usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}


def as_fresh_completion(completion: dict) -> dict:
    """A cached answer gets a new id and timestamp."""
    return {**completion, "id": new_completion_id(), "created": int(time.time())}


def completion_to_chunks(completion: dict, want_usage: bool) -> list[dict]:
    """Replay a cached completion as a stream."""
    cid, created, model = completion["id"], completion["created"], completion.get("model", "")
    choice = completion["choices"][0]
    msg = choice["message"]
    out = [chunk(cid, model, created, {"role": "assistant", "content": ""})]
    if msg.get("content"):
        out.append(chunk(cid, model, created, {"content": msg["content"]}))
    if msg.get("tool_calls"):
        out.append(chunk(cid, model, created, {"tool_calls": [
            {"index": i, **tc} for i, tc in enumerate(msg["tool_calls"])]}))
    out.append(chunk(cid, model, created, {}, choice["finish_reason"]))
    if want_usage and completion.get("usage"):
        out.append({"id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
                    "choices": [], "usage": completion["usage"]})
    return out

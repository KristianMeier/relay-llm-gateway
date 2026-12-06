"""A fake provider for tests, demos and load tests. It never calls a network.

It answers with a deterministic echo of the last user message. If the request
has tools and tool_choice is "required" or names a function, it answers with
a call to the first (or named) tool instead.

Options (provider `options` in relay.yaml):
  latency_ms:  delay before the response (or before the first chunk)
  chunk_delay_ms: delay between stream chunks
  reply:       fixed reply text instead of the echo
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator

from relay.providers.base import (
    Provider,
    chunk,
    completion,
    include_usage,
    new_completion_id,
    new_tool_call_id,
    text_of,
    usage_chunk,
)


def _count_tokens(text: str) -> int:
    return max(1, len(text.split()))


class FakeProvider(Provider):
    @property
    def opts(self) -> dict:
        return self.config.options

    def _reply(self, req: dict) -> str:
        if self.opts.get("reply"):
            return self.opts["reply"]
        last = next((m for m in reversed(req.get("messages") or []) if m.get("role") == "user"), None)
        content = last.get("content") if last else ""
        try:
            text = text_of(content)
        except Exception:
            text = "[non-text content]"
        return f"Echo: {text}"

    def _forced_tool(self, req: dict) -> dict | None:
        tools = req.get("tools") or []
        choice = req.get("tool_choice")
        if not tools or choice in (None, "auto", "none"):
            return None
        if isinstance(choice, dict):
            name = choice["function"]["name"]
            return next((t for t in tools if t["function"]["name"] == name), tools[0])
        return tools[0]

    def _prompt_tokens(self, req: dict) -> int:
        total = 0
        for m in req.get("messages") or []:
            c = m.get("content")
            total += _count_tokens(c if isinstance(c, str) else json.dumps(c))
        return total

    async def _sleep(self, key: str) -> None:
        ms = self.opts.get(key, 0)
        if ms:
            await asyncio.sleep(ms / 1000)

    async def chat(self, req: dict, model: str) -> dict:
        await self._sleep("latency_ms")
        tool = self._forced_tool(req)
        if tool:
            call = {"id": new_tool_call_id(), "type": "function",
                    "function": {"name": tool["function"]["name"], "arguments": "{}"}}
            message = {"role": "assistant", "content": None, "tool_calls": [call]}
            return completion(new_completion_id(), model, message, "tool_calls", self._prompt_tokens(req), 5)
        text = self._reply(req)
        message = {"role": "assistant", "content": text}
        return completion(new_completion_id(), model, message, "stop", self._prompt_tokens(req), _count_tokens(text))

    async def stream(self, req: dict, model: str) -> AsyncIterator[dict]:
        cid, created = new_completion_id(), int(time.time())
        await self._sleep("latency_ms")
        yield chunk(cid, model, created, {"role": "assistant", "content": ""})
        tool = self._forced_tool(req)
        if tool:
            yield chunk(cid, model, created, {"tool_calls": [{
                "index": 0, "id": new_tool_call_id(), "type": "function",
                "function": {"name": tool["function"]["name"], "arguments": "{}"},
            }]})
            yield chunk(cid, model, created, {}, "tool_calls")
            completion_tokens = 5
        else:
            text = self._reply(req)
            words = text.split(" ")
            for i, word in enumerate(words):
                await self._sleep("chunk_delay_ms")
                yield chunk(cid, model, created, {"content": word if i == 0 else " " + word})
            yield chunk(cid, model, created, {}, "stop")
            completion_tokens = _count_tokens(text)
        if include_usage(req):
            yield usage_chunk(cid, model, created, self._prompt_tokens(req), completion_tokens)

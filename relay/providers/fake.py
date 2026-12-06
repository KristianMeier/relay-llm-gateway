"""A fake provider for tests, demos, load tests and chaos tests. It never
calls a network.

It answers with a deterministic echo of the last user message. If the request
has tools and tool_choice is "required" or names a function, it answers with
a call to the first (or named) tool instead.

Options (provider `options` in relay.yaml, changeable at runtime through
`POST /admin/providers/{name}/fake`):

  latency_ms       delay before the response (or before the first chunk)
  chunk_delay_ms   delay between stream chunks
  reply            fixed reply text instead of the echo
  fail_mode        none | error | timeout | connection | cut_stream | stall
  failure_rate     probability (0-1) that a request fails, default 1
  error_status     HTTP status for fail_mode=error (default 500)
  cut_after_chunks content chunks sent before a cut_stream failure (default 1)
  seed             seed for the failure_rate dice

fail_mode behaviour, mirroring what the real adapters raise:
  error       ProviderError for `error_status` (retryable for 429/5xx)
  timeout     waits the provider's timeout_s, then a timeout error
  connection  connection refused
  cut_stream  stream breaks after `cut_after_chunks` content chunks
              (non-streaming requests fail with a connection reset)
  stall       stream sends the role chunk and then hangs
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import AsyncIterator

from relay.errors import ProviderError, client_status_for, status_is_retryable
from relay.providers.base import (
    Provider,
    embedding_response,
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
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.rng = random.Random(self.config.options.get("seed"))
        self.calls = 0

    @property
    def opts(self) -> dict:
        return self.config.options

    # -- failure injection ------------------------------------------------------

    def _failing_mode(self) -> str | None:
        mode = self.opts.get("fail_mode") or "none"
        if mode == "none":
            return None
        if self.rng.random() < float(self.opts.get("failure_rate", 1.0)):
            return mode
        return None

    async def _fail_before_response(self, mode: str | None, streaming: bool) -> None:
        if mode == "error":
            status = int(self.opts.get("error_status", 500))
            raise ProviderError(
                f"{self.name} returned HTTP {status}: simulated failure",
                provider=self.name, status_code=client_status_for(status),
                retryable=status_is_retryable(status), upstream_status=status,
            )
        if mode == "timeout":
            await asyncio.sleep(self.config.timeout_s)
            raise ProviderError(f"{self.name} timed out (simulated)", provider=self.name,
                                status_code=504, kind="timeout")
        if mode == "connection" or (mode == "cut_stream" and not streaming):
            raise ProviderError(f"{self.name} connection failed (simulated)", provider=self.name,
                                status_code=502, kind="connection")

    # -- answers ----------------------------------------------------------------

    def _reply(self, req: dict) -> str:
        if self.opts.get("reply"):
            return self.opts["reply"]
        last = next((m for m in reversed(req.get("messages") or []) if m.get("role") == "user"), None)
        try:
            text = text_of(last.get("content") if last else "")
        except Exception:  # noqa: BLE001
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

    supports_embeddings = True

    async def embed(self, inputs: list[str], model: str, body: dict) -> dict:
        """Deterministic bag-of-words vectors (option `embedding_dim`, default 64)."""
        from relay.cache.embeddings import HashEmbedder

        self.calls += 1
        await self._fail_before_response(self._failing_mode(), streaming=False)
        await self._sleep("latency_ms")
        vectors = HashEmbedder(int(self.opts.get("embedding_dim", 64))).embed_sync(inputs)
        return embedding_response(model, vectors, sum(_count_tokens(t) for t in inputs))

    async def chat(self, req: dict, model: str) -> dict:
        self.calls += 1
        await self._fail_before_response(self._failing_mode(), streaming=False)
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
        self.calls += 1
        mode = self._failing_mode()
        await self._fail_before_response(mode, streaming=True)
        cid, created = new_completion_id(), int(time.time())
        await self._sleep("latency_ms")
        yield chunk(cid, model, created, {"role": "assistant", "content": ""})
        if mode == "stall":
            await asyncio.sleep(3600)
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
            cut_after = int(self.opts.get("cut_after_chunks", 1))
            for i, word in enumerate(text.split(" ")):
                if mode == "cut_stream" and i >= cut_after:
                    raise ProviderError(f"{self.name} stream cut (simulated)", provider=self.name,
                                        status_code=502, kind="stream")
                await self._sleep("chunk_delay_ms")
                yield chunk(cid, model, created, {"content": word if i == 0 else " " + word})
            yield chunk(cid, model, created, {}, "stop")
            completion_tokens = _count_tokens(text)
        if include_usage(req):
            yield usage_chunk(cid, model, created, self._prompt_tokens(req), completion_tokens)

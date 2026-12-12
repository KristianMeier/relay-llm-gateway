"""Anthropic Messages API adapter (raw HTTP over httpx).

Translates OpenAI chat-completions requests to `POST /v1/messages` and the
responses and stream events back. Notes on the current API
(anthropic-version 2026-10-21):

* `temperature`, `top_p` and `top_k` are rejected on every model, so they
  are dropped from the translated request.
* Claude Opus 5.5, Sonnet 5.5 and Fable/Mythos 5.1+ reject forced tool choice
  (`any` / `tool`). For those, OpenAI's "required" or a named function
  becomes `auto` plus a system instruction naming the tool.
* `thinking` blocks (adaptive thinking is on by default on current models)
  are not part of OpenAI's format and are left out of the response.
* `stop_reason: "refusal"` maps to finish_reason "content_filter".
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator

import httpx

from relay.errors import BadRequest, ProviderError
from relay.providers.base import (
    Provider,
    chunk,
    completion,
    include_usage,
    max_tokens_of,
    stop_list,
    text_of,
    usage_chunk,
)
from relay.sse import iter_sse

API_VERSION = "2026-10-21"
DEFAULT_BASE_URL = "https://api.anthropic.com"

# Models that return 400 on tool_choice {type: any} / {type: tool}.
NO_FORCED_TOOL_CHOICE = (
    "claude-opus-5-5",
    "claude-sonnet-5-5",
    "claude-fable-5-1",
    "claude-fable-5-2",
    "claude-mythos-5-1",
    "claude-mythos-5-2",
)

# Models that accept server-side refusal fallback (`fallbacks: "default"`).
SERVER_FALLBACK_MODELS = (
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-5",
    "claude-fable-5-1",
    "claude-fable-5-2",
)
SERVER_FALLBACK_BETA = "server-side-fallback-2026-07-01"

FINISH_REASONS = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "pause_turn": "stop",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
    "tool_use": "tool_calls",
    "refusal": "content_filter",
}


def _matches(model: str, names: tuple[str, ...]) -> bool:
    return any(model == n or model.startswith(n + "-") for n in names)


# --------------------------------------------------------------------------
# Request translation
# --------------------------------------------------------------------------


def _image_block(part: dict) -> dict:
    image = part.get("image_url")
    url = image.get("url") if isinstance(image, dict) else image
    if not url:
        raise BadRequest("image_url part without a url")
    if url.startswith("data:"):
        header, _, data = url.partition(",")
        media_type = header[5:].split(";")[0]
        return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}}
    return {"type": "image", "source": {"type": "url", "url": url}}


def _content_blocks(content) -> list[dict]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    blocks = []
    for part in content:
        kind = part.get("type")
        if kind == "text":
            if part.get("text"):
                blocks.append({"type": "text", "text": part["text"]})
        elif kind == "image_url":
            blocks.append(_image_block(part))
        else:
            raise BadRequest(f"Content part type '{kind}' is not supported by the Anthropic adapter")
    return blocks


def _tool_result_content(content):
    if isinstance(content, str) or content is None:
        return content or ""
    return [{"type": "text", "text": p.get("text", "")} for p in content if p.get("type") == "text"]


def to_anthropic(req: dict, model: str, default_max_tokens: int, *, server_fallback: bool = False) -> dict:
    system_parts: list[str] = []
    messages: list[dict] = []

    def push(role: str, blocks: list[dict]) -> None:
        if not blocks:
            return
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(blocks)  # tool results + text in one user turn
        else:
            messages.append({"role": role, "content": blocks})

    for m in req.get("messages") or []:
        role = m.get("role")
        if role in ("system", "developer"):
            system_parts.append(text_of(m.get("content")))
        elif role == "user":
            push("user", _content_blocks(m.get("content")))
        elif role == "assistant":
            blocks = _content_blocks(m.get("content"))
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError as exc:
                    raise BadRequest(f"tool call {tc.get('id')} has invalid JSON arguments") from exc
                if not isinstance(args, dict):
                    raise BadRequest(f"tool call {tc.get('id')} arguments must be a JSON object")
                blocks.append({"type": "tool_use", "id": tc["id"], "name": fn["name"], "input": args})
            push("assistant", blocks)
        elif role == "tool":
            push("user", [{
                "type": "tool_result",
                "tool_use_id": m["tool_call_id"],
                "content": _tool_result_content(m.get("content")),
            }])
        else:
            raise BadRequest(f"Message role '{role}' is not supported")

    if not messages:
        raise BadRequest("At least one user message is required")

    body: dict = {
        "model": model,
        "max_tokens": max_tokens_of(req, default_max_tokens),
        "messages": messages,
    }

    if req.get("tools"):
        tools = []
        for t in req["tools"]:
            if t.get("type") != "function":
                raise BadRequest(f"Tool type '{t.get('type')}' is not supported")
            fn = t["function"]
            tool = {
                "name": fn["name"],
                "description": fn.get("description", ""),
                "input_schema": fn.get("parameters") or {"type": "object", "properties": {}},
            }
            if fn.get("strict"):
                tool["strict"] = True
            tools.append(tool)
        body["tools"] = tools

        choice, note = _tool_choice(req.get("tool_choice"), model)
        if note:
            system_parts.append(note)
        if req.get("parallel_tool_calls") is False and choice["type"] != "none":
            choice["disable_parallel_tool_use"] = True
        body["tool_choice"] = choice

    if system_parts:
        body["system"] = "\n\n".join(p for p in system_parts if p)
    stops = stop_list(req)
    if stops:
        body["stop_sequences"] = stops
    if req.get("user"):
        body["metadata"] = {"user_id": str(req["user"])[:256]}
    effort = req.get("reasoning_effort")
    if effort == "none" and "haiku" in model:
        body["thinking"] = {"type": "disabled"}
    elif effort and "-4-5" not in model:  # 4.5 models have no effort; Sonnet and Opus 5.5 always think
        body["output_config"] = {"effort": "low" if effort in ("none", "minimal") else effort}
    if server_fallback and _matches(model, SERVER_FALLBACK_MODELS):
        body["fallbacks"] = "default"
    # temperature / top_p / top_k: rejected by API version 2026-10-21, dropped.
    return body


def _tool_choice(choice, model: str) -> tuple[dict, str | None]:
    """Return (anthropic tool_choice, optional system note)."""
    forced_ok = not _matches(model, NO_FORCED_TOOL_CHOICE)
    if choice in (None, "auto"):
        return {"type": "auto"}, None
    if choice == "none":
        return {"type": "none"}, None
    if choice == "required":
        if forced_ok:
            return {"type": "any"}, None
        return {"type": "auto"}, "You must answer this turn by calling one of the available tools."
    if isinstance(choice, dict) and choice.get("type") == "function":
        name = choice["function"]["name"]
        if forced_ok:
            return {"type": "tool", "name": name}, None
        return {"type": "auto"}, f"You must answer this turn by calling the tool `{name}`."
    raise BadRequest(f"Unsupported tool_choice: {choice!r}")


# --------------------------------------------------------------------------
# Response translation
# --------------------------------------------------------------------------


def _usage(u: dict) -> tuple[int, int]:
    prompt = (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) + (
        u.get("cache_creation_input_tokens") or 0
    )
    return prompt, u.get("output_tokens") or 0


def from_anthropic(msg: dict) -> dict:
    text = "".join(b.get("text", "") for b in msg.get("content", []) if b.get("type") == "text")
    tool_calls = [
        {
            "id": b["id"],
            "type": "function",
            "function": {"name": b["name"], "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)},
        }
        for b in msg.get("content", [])
        if b.get("type") == "tool_use"
    ]
    message: dict = {"role": "assistant", "content": text if (text or not tool_calls) else None}
    if tool_calls:
        message["tool_calls"] = tool_calls
    stop = msg.get("stop_reason")
    if stop == "refusal":
        message["refusal"] = (msg.get("stop_details") or {}).get("explanation") or "Refused by the model"
    prompt, out = _usage(msg.get("usage") or {})
    return completion(
        "chatcmpl-" + msg.get("id", ""),
        msg.get("model", ""),
        message,
        FINISH_REASONS.get(stop, "stop"),
        prompt,
        out,
    )


class AnthropicProvider(Provider):
    default_base_url = DEFAULT_BASE_URL

    def _headers(self, body: dict) -> dict:
        key = self.config.api_key()
        if not key:
            raise ProviderError(
                f"{self.name}: no API key (set {self.config.api_key_env})",
                provider=self.name, status_code=500, retryable=False, kind="config",
            )
        headers = {"x-api-key": key, "anthropic-version": API_VERSION, "content-type": "application/json"}
        if "fallbacks" in body:
            headers["anthropic-beta"] = SERVER_FALLBACK_BETA
        return headers

    def _body(self, req: dict, model: str) -> dict:
        return to_anthropic(
            req, model, self.default_max_tokens,
            server_fallback=bool(self.config.options.get("server_fallback", True)),
        )

    async def chat(self, req: dict, model: str) -> dict:
        body = self._body(req, model)
        try:
            r = await self.client.post("/v1/messages", json=body, headers=self._headers(body))
        except httpx.TransportError as exc:
            raise self.transport_error(exc) from exc
        if r.status_code >= 400:
            raise self.http_error(r)
        return from_anthropic(r.json())

    async def stream(self, req: dict, model: str) -> AsyncIterator[dict]:
        body = self._body(req, model)
        body["stream"] = True
        headers = self._headers(body)
        try:
            async with self.client.stream("POST", "/v1/messages", json=body, headers=headers) as r:
                if r.status_code >= 400:
                    raise self.http_error(r, await r.aread())
                async for c in translate_stream(iter_sse(r), include_usage(req), self.name):
                    yield c
        except httpx.TransportError as exc:
            raise self.transport_error(exc) from exc


async def translate_stream(events, want_usage: bool, provider: str = "anthropic") -> AsyncIterator[dict]:
    """Turn Anthropic stream events into OpenAI chunk dicts."""
    cid, model, created = "chatcmpl-", "", int(time.time())
    prompt = out = 0
    tool_index: dict[int, int] = {}  # anthropic block index -> openai tool_call index
    finish = "stop"
    async for _event, data in events:
        ev = json.loads(data)
        kind = ev.get("type")
        if kind == "message_start":
            msg = ev["message"]
            cid, model = "chatcmpl-" + msg.get("id", ""), msg.get("model", "")
            prompt, out = _usage(msg.get("usage") or {})
            yield chunk(cid, model, created, {"role": "assistant", "content": ""})
        elif kind == "content_block_start":
            block = ev["content_block"]
            if block.get("type") == "tool_use":
                idx = len(tool_index)
                tool_index[ev["index"]] = idx
                yield chunk(cid, model, created, {"tool_calls": [{
                    "index": idx, "id": block["id"], "type": "function",
                    "function": {"name": block["name"], "arguments": ""},
                }]})
            elif block.get("type") == "text" and block.get("text"):
                yield chunk(cid, model, created, {"content": block["text"]})
        elif kind == "content_block_delta":
            delta = ev["delta"]
            if delta.get("type") == "text_delta":
                yield chunk(cid, model, created, {"content": delta["text"]})
            elif delta.get("type") == "input_json_delta" and ev["index"] in tool_index:
                yield chunk(cid, model, created, {"tool_calls": [{
                    "index": tool_index[ev["index"]],
                    "function": {"arguments": delta.get("partial_json", "")},
                }]})
            # thinking_delta / signature_delta / citations: not part of OpenAI's format
        elif kind == "message_delta":
            stop = (ev.get("delta") or {}).get("stop_reason")
            if stop:
                finish = FINISH_REASONS.get(stop, "stop")
            usage = ev.get("usage") or {}
            if usage.get("output_tokens") is not None:
                out = usage["output_tokens"]
            if usage.get("input_tokens") is not None:
                prompt, _ = _usage({**usage, "output_tokens": 0})
        elif kind == "message_stop":
            yield chunk(cid, model, created, {}, finish)
            if want_usage:
                yield usage_chunk(cid, model, created, prompt, out)
            return
        elif kind == "error":
            err = ev.get("error") or {}
            raise ProviderError(
                f"{provider} stream error: {err.get('type')}: {err.get('message')}",
                provider=provider, status_code=502, kind="stream",
                retryable=err.get("type") in ("overloaded_error", "api_error", "rate_limit_error"),
            )
        # ping and unknown event types are ignored
    raise ProviderError(f"{provider} stream ended before message_stop", provider=provider, kind="stream")

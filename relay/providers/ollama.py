"""Ollama adapter using the native `/api/chat` endpoint (NDJSON streaming).

Differences from OpenAI that the adapter bridges:
* message content is a string; images are a separate list of base64 strings
* tool call arguments are JSON objects, not strings, and calls carry no id
  (the gateway generates `call_...` ids and maps them back to tool names)
* sampling and length settings live under `options` (`num_predict`, `stop`, ...)
* streamed tool calls arrive whole in one chunk
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator

import httpx

from relay.errors import BadRequest, ProviderError
from relay.providers.base import (
    Provider,
    embedding_response,
    chunk,
    completion,
    include_usage,
    new_completion_id,
    new_tool_call_id,
    stop_list,
    usage_chunk,
)


def _split_content(content) -> tuple[str, list[str]]:
    if content is None:
        return "", []
    if isinstance(content, str):
        return content, []
    text, images = [], []
    for part in content:
        if part.get("type") == "text":
            text.append(part.get("text", ""))
        elif part.get("type") == "image_url":
            image = part["image_url"]
            url = image.get("url") if isinstance(image, dict) else image
            if not url.startswith("data:"):
                raise BadRequest("Ollama only accepts images as base64 data URLs")
            images.append(url.partition(",")[2])
        else:
            raise BadRequest(f"Content part type '{part.get('type')}' is not supported by the Ollama adapter")
    return "".join(text), images


def to_ollama(req: dict, model: str, stream: bool) -> dict:
    messages = []
    tool_names: dict[str, str] = {}
    for m in req.get("messages") or []:
        role = m.get("role")
        if role == "developer":
            role = "system"
        text, images = _split_content(m.get("content"))
        out: dict = {"role": role, "content": text}
        if images:
            out["images"] = images
        if role == "assistant" and m.get("tool_calls"):
            calls = []
            for tc in m["tool_calls"]:
                fn = tc["function"]
                tool_names[tc["id"]] = fn["name"]
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError as exc:
                    raise BadRequest(f"tool call {tc['id']} has invalid JSON arguments") from exc
                calls.append({"function": {"name": fn["name"], "arguments": args}})
            out["tool_calls"] = calls
        if role == "tool":
            name = tool_names.get(m.get("tool_call_id", ""))
            if name:
                out["tool_name"] = name
        messages.append(out)

    body: dict = {"model": model, "messages": messages, "stream": stream}
    if req.get("tools"):
        body["tools"] = req["tools"]
    options = {}
    for src, dst in (("temperature", "temperature"), ("top_p", "top_p"), ("seed", "seed")):
        if req.get(src) is not None:
            options[dst] = req[src]
    max_tokens = req.get("max_completion_tokens") or req.get("max_tokens")
    if max_tokens:
        options["num_predict"] = int(max_tokens)
    if stop_list(req):
        options["stop"] = stop_list(req)
    if options:
        body["options"] = options
    fmt = req.get("response_format") or {}
    if fmt.get("type") == "json_object":
        body["format"] = "json"
    elif fmt.get("type") == "json_schema":
        body["format"] = (fmt.get("json_schema") or {}).get("schema", "json")
    return body


def _tool_calls(raw: list[dict], start: int = 0) -> list[dict]:
    return [
        {
            "index": start + i,
            "id": new_tool_call_id(),
            "type": "function",
            "function": {
                "name": c["function"]["name"],
                "arguments": json.dumps(c["function"].get("arguments") or {}, ensure_ascii=False),
            },
        }
        for i, c in enumerate(raw)
    ]


def _finish(done_reason: str | None, had_tools: bool) -> str:
    if had_tools:
        return "tool_calls"
    return "length" if done_reason == "length" else "stop"


def from_ollama(obj: dict) -> dict:
    msg = obj.get("message") or {}
    calls = _tool_calls(msg.get("tool_calls") or [])
    for c in calls:
        c.pop("index")
    message: dict = {"role": "assistant", "content": msg.get("content") or (None if calls else "")}
    if calls:
        message["tool_calls"] = calls
    return completion(
        new_completion_id(),
        obj.get("model", ""),
        message,
        _finish(obj.get("done_reason"), bool(calls)),
        obj.get("prompt_eval_count") or 0,
        obj.get("eval_count") or 0,
    )


class OllamaProvider(Provider):
    default_base_url = "http://localhost:11434"

    supports_embeddings = True

    async def embed(self, inputs: list[str], model: str, body: dict) -> dict:
        try:
            r = await self.client.post("/api/embed", json={"model": model, "input": inputs})
        except httpx.TransportError as exc:
            raise self.transport_error(exc) from exc
        if r.status_code >= 400:
            raise self.http_error(r)
        data = r.json()
        return embedding_response(model, data.get("embeddings") or [], int(data.get("prompt_eval_count") or 0))

    async def chat(self, req: dict, model: str) -> dict:
        try:
            r = await self.client.post("/api/chat", json=to_ollama(req, model, False))
        except httpx.TransportError as exc:
            raise self.transport_error(exc) from exc
        if r.status_code >= 400:
            raise self.http_error(r)
        return from_ollama(r.json())

    async def stream(self, req: dict, model: str) -> AsyncIterator[dict]:
        cid, created = new_completion_id(), int(time.time())
        n_tools = 0
        first = True
        try:
            async with self.client.stream("POST", "/api/chat", json=to_ollama(req, model, True)) as r:
                if r.status_code >= 400:
                    raise self.http_error(r, await r.aread())
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    obj = json.loads(line)
                    if "error" in obj:
                        raise ProviderError(f"{self.name} stream error: {obj['error']}", provider=self.name, kind="stream")
                    name = obj.get("model", model)
                    if first:
                        yield chunk(cid, name, created, {"role": "assistant", "content": ""})
                        first = False
                    msg = obj.get("message") or {}
                    if msg.get("content"):
                        yield chunk(cid, name, created, {"content": msg["content"]})
                    if msg.get("tool_calls"):
                        calls = _tool_calls(msg["tool_calls"], n_tools)
                        n_tools += len(calls)
                        yield chunk(cid, name, created, {"tool_calls": calls})
                    if obj.get("done"):
                        yield chunk(cid, name, created, {}, _finish(obj.get("done_reason"), n_tools > 0))
                        if include_usage(req):
                            yield usage_chunk(
                                cid, name, created, obj.get("prompt_eval_count") or 0, obj.get("eval_count") or 0
                            )
                        return
        except httpx.TransportError as exc:
            raise self.transport_error(exc) from exc
        raise ProviderError(f"{self.name} stream ended before done", provider=self.name, kind="stream")

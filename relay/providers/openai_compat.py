"""Adapter for any OpenAI-compatible chat-completions API (OpenAI, Groq,
Mistral, Together, OpenRouter, vLLM, LM Studio, ...). The format is already
OpenAI's, so the request is passed through with the upstream model name
swapped in.

options:
  extra_body: fields added to every chat request, e.g. OpenRouter's
              `provider: {data_collection: deny}`. They win over the client's.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx

from relay.errors import ProviderError, client_status_for, status_is_retryable
from relay.providers.base import Provider
from relay.sse import iter_sse

# Fields the gateway handles itself and never forwards upstream.
GATEWAY_FIELDS = {"stream", "relay"}


class OpenAICompatProvider(Provider):
    default_base_url = "https://api.openai.com/v1"
    supports_embeddings = True

    def _headers(self) -> dict:
        key = self.config.api_key()
        return {"authorization": f"Bearer {key}"} if key else {}

    def _body(self, req: dict, model: str, stream: bool) -> dict:
        body = {k: v for k, v in req.items() if k not in GATEWAY_FIELDS}
        body.update(self.config.options.get("extra_body") or {})
        body["model"] = model
        if stream:
            body["stream"] = True
        return body

    def _raise_body_error(self, obj: dict, kind: str) -> None:
        """A router such as OpenRouter has already sent 200 when the model
        fails, so the error comes in the body: at the top level or on the
        choice, next to partial content."""
        choice = (obj.get("choices") or [{}])[0]
        error = obj.get("error") or choice.get("error")
        if not error:
            return
        code = error.get("code") if isinstance(error, dict) else None
        status = code if isinstance(code, int) and 400 <= code < 600 else None
        raise ProviderError(
            f"{self.name} {kind} error: {str(error)[:500]}", provider=self.name, kind=kind,
            status_code=client_status_for(status) if status else 502,
            retryable=status_is_retryable(status) if status else True,
            upstream_status=status,
        )

    async def chat(self, req: dict, model: str) -> dict:
        try:
            r = await self.client.post("/chat/completions", json=self._body(req, model, False), headers=self._headers())
        except httpx.TransportError as exc:
            raise self.transport_error(exc) from exc
        if r.status_code >= 400:
            raise self.http_error(r)
        obj = r.json()
        self._raise_body_error(obj, "http")
        return obj

    async def stream(self, req: dict, model: str) -> AsyncIterator[dict]:
        body = self._body(req, model, True)
        try:
            async with self.client.stream("POST", "/chat/completions", json=body, headers=self._headers()) as r:
                if r.status_code >= 400:
                    raise self.http_error(r, await r.aread())
                async for _event, data in iter_sse(r):
                    if data.strip() == "[DONE]":
                        return
                    obj = json.loads(data)
                    self._raise_body_error(obj, "stream")
                    yield obj
        except httpx.TransportError as exc:
            raise self.transport_error(exc) from exc
        raise ProviderError(f"{self.name} stream ended without [DONE]", provider=self.name, kind="stream")

    async def embed(self, inputs: list[str], model: str, body: dict) -> dict:
        req = {k: v for k, v in body.items() if k in ("dimensions", "user")}
        req.update(model=model, input=inputs, encoding_format="float")
        try:
            r = await self.client.post("/embeddings", json=req, headers=self._headers())
        except httpx.TransportError as exc:
            raise self.transport_error(exc) from exc
        if r.status_code >= 400:
            raise self.http_error(r)
        return r.json()

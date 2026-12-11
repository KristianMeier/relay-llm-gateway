"""Provider interface.

Every adapter speaks OpenAI's chat-completions format on the gateway side:
`chat()` returns a `chat.completion` dict and `stream()` yields
`chat.completion.chunk` dicts. Each adapter translates to and from its
upstream API and raises ProviderError on upstream failure.
"""

from __future__ import annotations

import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

import httpx

from relay.config import ProviderConfig
from relay.errors import BadRequest, ProviderError, client_status_for, status_is_retryable
from relay.providers.transport import ShardedTransport


class Provider(ABC):
    default_base_url = ""
    supports_embeddings = False

    def __init__(self, name: str, config: ProviderConfig, *, default_max_tokens: int = 4096):
        self.name = name
        self.config = config
        self.default_max_tokens = default_max_tokens
        self._client: httpx.AsyncClient | None = None

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.config.base_url or self.default_base_url,
                timeout=httpx.Timeout(self.config.timeout_s, connect=self.config.connect_timeout_s),
                transport=ShardedTransport(self.config.max_connections),
            )
        return self._client

    @abstractmethod
    async def chat(self, req: dict, model: str) -> dict: ...

    @abstractmethod
    def stream(self, req: dict, model: str) -> AsyncIterator[dict]: ...

    async def embed(self, inputs: list[str], model: str, body: dict) -> dict:
        """Return an OpenAI `list` of float embeddings for `inputs`."""
        raise ProviderError(f"{self.name} has no embeddings API", provider=self.name, kind="config")

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    # -- helpers shared by the HTTP adapters ---------------------------------

    def http_error(self, response: httpx.Response, body: bytes | None = None) -> ProviderError:
        text = (body if body is not None else response.content).decode(errors="replace")[:500]
        status = response.status_code
        retry_after = None
        try:
            retry_after = float(response.headers.get("retry-after", ""))
        except ValueError:
            pass
        return ProviderError(
            f"{self.name} returned HTTP {status}: {text}",
            provider=self.name,
            status_code=client_status_for(status),
            retryable=status_is_retryable(status),
            upstream_status=status,
            retry_after=retry_after,
        )

    def transport_error(self, exc: Exception) -> ProviderError:
        if isinstance(exc, httpx.TimeoutException):
            return ProviderError(
                f"{self.name} timed out ({type(exc).__name__})",
                provider=self.name, status_code=504, kind="timeout",
            )
        return ProviderError(
            f"{self.name} connection failed ({type(exc).__name__}: {exc})",
            provider=self.name, status_code=502, kind="connection",
        )


def new_completion_id() -> str:
    return "chatcmpl-" + uuid.uuid4().hex[:24]


def new_tool_call_id() -> str:
    return "call_" + uuid.uuid4().hex[:24]


def chunk(cid: str, model: str, created: int, delta: dict, finish_reason: str | None = None) -> dict:
    return {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason, "logprobs": None}],
    }


def usage_chunk(cid: str, model: str, created: int, prompt: int, completion: int) -> dict:
    return {
        "id": cid,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
    }


def completion(cid: str, model: str, message: dict, finish_reason: str, prompt: int, completion_tokens: int) -> dict:
    return {
        "id": cid,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason, "logprobs": None}],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt + completion_tokens,
        },
    }


def text_of(content) -> str:
    """Flatten OpenAI message content (string or list of parts) to text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for part in content:
        if part.get("type") == "text":
            parts.append(part.get("text", ""))
        else:
            raise BadRequest(f"Content part type '{part.get('type')}' is not supported here")
    return "".join(parts)


def max_tokens_of(req: dict, default: int) -> int:
    value = req.get("max_completion_tokens") or req.get("max_tokens")
    return int(value) if value else default


def stop_list(req: dict) -> list[str] | None:
    stop = req.get("stop")
    if stop is None:
        return None
    return [stop] if isinstance(stop, str) else list(stop)


def include_usage(req: dict) -> bool:
    return bool((req.get("stream_options") or {}).get("include_usage"))


def embedding_response(model: str, vectors, prompt_tokens: int) -> dict:
    """OpenAI's embeddings response, floats (base64 is applied by the API layer)."""
    return {
        "object": "list",
        "model": model,
        "data": [{"object": "embedding", "index": i, "embedding": [float(x) for x in v]}
                 for i, v in enumerate(vectors)],
        "usage": {"prompt_tokens": prompt_tokens, "total_tokens": prompt_tokens},
    }

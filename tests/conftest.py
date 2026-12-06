"""Shared fixtures. No test may reach a real provider: upstream hosts are
*.test names mocked with respx, or the in-process fake provider."""

from __future__ import annotations

import json
import socket
from contextlib import asynccontextmanager
import threading
import time

import fakeredis
import httpx
import pytest
import uvicorn

from relay.app import create_app
from relay.config import Settings
from relay.db import Database

ANTHROPIC = "https://anthropic.test"
OPENAI = "https://openai.test/v1"
OLLAMA = "http://ollama.test"


def make_settings(**overrides) -> Settings:
    raw = {
        "default_max_tokens": 1024,
        "auth": {"required": False},
        "reliability": {"max_attempts": 2, "base_delay_s": 0.001, "max_delay_s": 0.005,
                        "first_chunk_timeout_s": 2.0},
        "providers": {
            "anthropic": {"type": "anthropic", "base_url": ANTHROPIC, "api_key_env": "TEST_ANTHROPIC_KEY",
                          "models": ["claude-sonnet-5-5", "claude-haiku-5-5"]},
            "openai": {"type": "openai_compat", "base_url": OPENAI, "api_key_env": "TEST_OPENAI_KEY",
                       "models": ["gpt-test"]},
            "ollama": {"type": "ollama", "base_url": OLLAMA, "models": ["llama3.2"]},
            "fake": {"type": "fake", "models": ["echo"]},
        },
        "aliases": {
            "smart": {"targets": [{"provider": "anthropic", "model": "claude-sonnet-5-5"}]},
            "fast": {"targets": [{"provider": "anthropic", "model": "claude-haiku-5-5"}]},
            "oai": {"targets": [{"provider": "openai", "model": "gpt-test"}]},
            "local": {"targets": [{"provider": "ollama", "model": "llama3.2"}]},
            "echo": {"targets": [{"provider": "fake", "model": "echo"}]},
        },
    }
    raw.update(overrides)
    return Settings.model_validate(raw)


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    monkeypatch.setenv("TEST_ANTHROPIC_KEY", "sk-ant-test")
    monkeypatch.setenv("TEST_OPENAI_KEY", "sk-openai-test")


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def make_app(tmp_path):
    """Build the app with fakeredis and a throwaway SQLite database."""
    def factory(settings: Settings, **kw):
        db = Database("sqlite+aiosqlite:///" + (tmp_path / "relay.db").as_posix())
        return create_app(settings, redis=kw.pop("redis", None) or fakeredis.FakeAsyncRedis(), db=db, **kw)
    return factory


@asynccontextmanager
async def serve(app):
    """Run the app's lifespan and give an in-process HTTP client."""
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://relay") as c:
            yield c


@pytest.fixture
async def client(settings, make_app):
    async with serve(make_app(settings)) as c:
        yield c


@pytest.fixture
def live_server(settings, make_app):
    """Run the gateway on a real localhost port (for the official OpenAI client)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(make_app(settings), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started:
        if time.time() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


# -- upstream payload builders ---------------------------------------------


def anthropic_sse(events: list[dict]) -> bytes:
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


def anthropic_text_and_tool_events(model: str = "claude-sonnet-5-5") -> list[dict]:
    return [
        {"type": "message_start", "message": {
            "id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [],
            "stop_reason": None, "usage": {"input_tokens": 12, "cache_read_input_tokens": 3, "output_tokens": 1}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "ping"},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Let me "}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "check."}},
        {"type": "content_block_stop", "index": 1},
        {"type": "content_block_start", "index": 2, "content_block": {
            "type": "tool_use", "id": "toolu_1", "name": "get_weather", "input": {}}},
        {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '{"city": '}},
        {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '"Aarhus"}'}},
        {"type": "content_block_stop", "index": 2},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 25}},
        {"type": "message_stop"},
    ]


def anthropic_text_events(text: str = "Hej verden", model: str = "claude-sonnet-5-5") -> list[dict]:
    return [
        {"type": "message_start", "message": {
            "id": "msg_2", "type": "message", "role": "assistant", "model": model, "content": [],
            "stop_reason": None, "usage": {"input_tokens": 5, "output_tokens": 1}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        *[{"type": "content_block_delta", "index": 0,
           "delta": {"type": "text_delta", "text": w if i == 0 else " " + w}}
          for i, w in enumerate(text.split(" "))],
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 4}},
        {"type": "message_stop"},
    ]


def anthropic_message(content: list[dict], stop_reason: str = "end_turn", model: str = "claude-sonnet-5-5") -> dict:
    return {
        "id": "msg_9", "type": "message", "role": "assistant", "model": model, "content": content,
        "stop_reason": stop_reason, "stop_details": None,
        "usage": {"input_tokens": 20, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
                  "output_tokens": 7},
    }


def openai_sse(chunks: list[dict]) -> bytes:
    return b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in chunks) + b"data: [DONE]\n\n"


def ndjson(objs: list[dict]) -> bytes:
    return b"".join(json.dumps(o).encode() + b"\n" for o in objs)


WEATHER_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get the weather for a city",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
    },
}

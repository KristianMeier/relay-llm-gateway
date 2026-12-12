"""Ollama and OpenAI-compatible adapters."""

import json

import httpx
import pytest
import respx

from relay.config import ProviderConfig
from relay.errors import BadRequest, ProviderError
from relay.providers.ollama import OllamaProvider, from_ollama, to_ollama
from relay.providers.openai_compat import OpenAICompatProvider
from tests.conftest import OLLAMA, OPENAI, WEATHER_TOOL, ndjson, openai_sse


def test_to_ollama_maps_tools_images_and_options():
    body = to_ollama({
        "messages": [
            {"role": "developer", "content": "Be brief."},
            {"role": "user", "content": [{"type": "text", "text": "Hvad er det?"},
                                         {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_1", "type": "function",
                 "function": {"name": "get_weather", "arguments": '{"city": "Vejle"}'}}]},
            {"role": "tool", "tool_call_id": "call_1", "content": "7 grader"},
        ],
        "tools": [WEATHER_TOOL], "temperature": 0.1, "max_tokens": 50, "stop": ["\n\n"],
        "response_format": {"type": "json_object"},
    }, "llama3.2", stream=False)
    m = body["messages"]
    assert m[0] == {"role": "system", "content": "Be brief."}
    assert m[1] == {"role": "user", "content": "Hvad er det?", "images": ["QUJD"]}
    assert m[2]["tool_calls"] == [{"function": {"name": "get_weather", "arguments": {"city": "Vejle"}}}]
    assert m[3] == {"role": "tool", "content": "7 grader", "tool_name": "get_weather"}
    assert body["options"] == {"temperature": 0.1, "num_predict": 50, "stop": ["\n\n"]}
    assert body["format"] == "json" and body["stream"] is False and body["tools"] == [WEATHER_TOOL]


def test_ollama_rejects_remote_image_urls():
    with pytest.raises(BadRequest):
        to_ollama({"messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "https://x/y.png"}}]}]}, "m", False)


def test_from_ollama_tool_calls_get_ids_and_string_arguments():
    out = from_ollama({
        "model": "llama3.2", "done": True, "done_reason": "stop", "prompt_eval_count": 30, "eval_count": 9,
        "message": {"role": "assistant", "content": "",
                    "tool_calls": [{"function": {"name": "get_weather", "arguments": {"city": "Esbjerg"}}}]},
    })
    choice = out["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["content"] is None
    call = choice["message"]["tool_calls"][0]
    assert call["id"].startswith("call_") and call["type"] == "function"
    assert json.loads(call["function"]["arguments"]) == {"city": "Esbjerg"}
    assert out["usage"]["prompt_tokens"] == 30 and out["usage"]["completion_tokens"] == 9


def _ollama():
    return OllamaProvider("ollama", ProviderConfig(type="ollama", base_url=OLLAMA), default_max_tokens=256)


@respx.mock
async def test_ollama_stream_text_and_tool_call():
    respx.post(f"{OLLAMA}/api/chat").mock(return_value=httpx.Response(200, content=ndjson([
        {"model": "llama3.2", "message": {"role": "assistant", "content": "Hej"}, "done": False},
        {"model": "llama3.2", "message": {"role": "assistant", "content": "",
         "tool_calls": [{"function": {"name": "get_weather", "arguments": {"city": "Ribe"}}}]}, "done": False},
        {"model": "llama3.2", "message": {"role": "assistant", "content": ""}, "done": True,
         "done_reason": "stop", "prompt_eval_count": 11, "eval_count": 4},
    ])))
    chunks = [c async for c in _ollama().stream(
        {"messages": [{"role": "user", "content": "hi"}], "stream_options": {"include_usage": True}}, "llama3.2")]
    deltas = [c["choices"][0]["delta"] for c in chunks if c["choices"]]
    assert deltas[1] == {"content": "Hej"}
    assert deltas[2]["tool_calls"][0]["index"] == 0
    assert chunks[-2]["choices"][0]["finish_reason"] == "tool_calls"
    assert chunks[-1]["usage"]["total_tokens"] == 15


@respx.mock
async def test_ollama_error_line_mid_stream():
    respx.post(f"{OLLAMA}/api/chat").mock(return_value=httpx.Response(200, content=ndjson([
        {"model": "llama3.2", "message": {"role": "assistant", "content": "Hej"}, "done": False},
        {"error": "model runner crashed"},
    ])))
    with pytest.raises(ProviderError):
        [c async for c in _ollama().stream({"messages": [{"role": "user", "content": "hi"}]}, "llama3.2")]


def _openai():
    cfg = ProviderConfig(type="openai_compat", base_url=OPENAI, api_key_env="TEST_OPENAI_KEY")
    return OpenAICompatProvider("openai", cfg, default_max_tokens=256)


@respx.mock
async def test_openai_compat_passes_request_through_with_upstream_model():
    route = respx.post(f"{OPENAI}/chat/completions").mock(return_value=httpx.Response(200, json={
        "id": "x", "object": "chat.completion", "created": 1, "model": "gpt-test",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}))
    req = {"model": "oai", "messages": [{"role": "user", "content": "hi"}], "tools": [WEATHER_TOOL],
           "temperature": 0.3, "stream": False}
    await _openai().chat(req, "gpt-test")
    sent = json.loads(route.calls.last.request.content)
    assert sent["model"] == "gpt-test" and sent["tools"] == [WEATHER_TOOL] and sent["temperature"] == 0.3
    assert "stream" not in sent
    assert route.calls.last.request.headers["authorization"] == "Bearer sk-openai-test"


@respx.mock
async def test_openai_compat_stream_and_missing_done():
    chunks = [{"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "gpt-test",
               "choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}]}]
    respx.post(f"{OPENAI}/chat/completions").mock(return_value=httpx.Response(200, content=openai_sse(chunks)))
    got = [c async for c in _openai().stream({"messages": [{"role": "user", "content": "x"}]}, "gpt-test")]
    assert got == chunks
    # A stream cut off before [DONE] is an error, not a silent short answer.
    respx.post(f"{OPENAI}/chat/completions").mock(return_value=httpx.Response(
        200, content=openai_sse(chunks).replace(b"data: [DONE]\n\n", b"")))
    with pytest.raises(ProviderError):
        [c async for c in _openai().stream({"messages": [{"role": "user", "content": "x"}]}, "gpt-test")]


@respx.mock
@pytest.mark.parametrize("body, status, retryable", [
    ({"error": {"code": 502, "message": "model crashed"}}, 502, True),
    ({"error": {"code": 402, "message": "no credits"}}, 402, False),
    ({"choices": [{"index": 0, "message": {"role": "assistant", "content": "Half an ans"},
                   "finish_reason": "error", "error": {"code": 503, "message": "gone"}}]}, 503, True),
    ({"error": "no code"}, None, True),
])
async def test_openai_compat_error_in_a_200_body_is_an_error(body, status, retryable):
    respx.post(f"{OPENAI}/chat/completions").mock(return_value=httpx.Response(200, json=body))
    with pytest.raises(ProviderError) as e:
        await _openai().chat({"messages": [{"role": "user", "content": "x"}]}, "gpt-test")
    assert e.value.upstream_status == status and e.value.retryable is retryable


@respx.mock
async def test_openai_compat_error_on_a_stream_choice():
    chunks = [{"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "gpt-test",
               "choices": [{"index": 0, "delta": {}, "finish_reason": "error",
                            "error": {"code": 502, "message": "gone"}}]}]
    respx.post(f"{OPENAI}/chat/completions").mock(return_value=httpx.Response(200, content=openai_sse(chunks)))
    with pytest.raises(ProviderError):
        [c async for c in _openai().stream({"messages": [{"role": "user", "content": "x"}]}, "gpt-test")]


@respx.mock
async def test_openai_compat_extra_body_wins_over_the_request():
    route = respx.post(f"{OPENAI}/chat/completions").mock(return_value=httpx.Response(200, json={"choices": []}))
    cfg = ProviderConfig(type="openai_compat", base_url=OPENAI,
                         options={"extra_body": {"provider": {"data_collection": "deny"}}})
    await OpenAICompatProvider("or", cfg).chat(
        {"messages": [], "provider": {"data_collection": "allow"}}, "m")
    assert json.loads(route.calls.last.request.content)["provider"] == {"data_collection": "deny"}

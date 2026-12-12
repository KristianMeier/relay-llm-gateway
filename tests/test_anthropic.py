"""Anthropic adapter: request/response/stream translation, tool calls included."""

import json

import httpx
import pytest
import respx

from relay.config import ProviderConfig
from relay.errors import BadRequest, ProviderError
from relay.providers.anthropic import (
    API_VERSION,
    AnthropicProvider,
    from_anthropic,
    to_anthropic,
    translate_stream,
)
from tests.conftest import (
    ANTHROPIC,
    WEATHER_TOOL,
    anthropic_message,
    anthropic_sse,
    anthropic_text_and_tool_events,
)

TOOL_CONVERSATION = [
    {"role": "system", "content": "Be brief."},
    {"role": "developer", "content": [{"type": "text", "text": "Answer in Danish."}]},
    {"role": "user", "content": "Weather in Aarhus and Odense?"},
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "toolu_a", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "Aarhus"}'}},
        {"id": "toolu_b", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "Odense"}'}},
    ]},
    {"role": "tool", "tool_call_id": "toolu_a", "content": "8 grader"},
    {"role": "tool", "tool_call_id": "toolu_b", "content": [{"type": "text", "text": "9 grader"}]},
    {"role": "user", "content": "Which is warmer?"},
]


def test_tool_conversation_translates_to_anthropic_blocks():
    body = to_anthropic({"messages": TOOL_CONVERSATION, "tools": [WEATHER_TOOL]}, "claude-haiku-5-5", 1024)

    assert body["system"] == "Be brief.\n\nAnswer in Danish."
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
    assistant = body["messages"][1]["content"]
    assert assistant == [
        {"type": "tool_use", "id": "toolu_a", "name": "get_weather", "input": {"city": "Aarhus"}},
        {"type": "tool_use", "id": "toolu_b", "name": "get_weather", "input": {"city": "Odense"}},
    ]
    # Both tool results and the follow-up question land in ONE user turn,
    # tool results first (parallel results must share a message).
    last = body["messages"][2]["content"]
    assert last[0] == {"type": "tool_result", "tool_use_id": "toolu_a", "content": "8 grader"}
    assert last[1] == {"type": "tool_result", "tool_use_id": "toolu_b",
                       "content": [{"type": "text", "text": "9 grader"}]}
    assert last[2] == {"type": "text", "text": "Which is warmer?"}
    assert body["tools"] == [{
        "name": "get_weather",
        "description": "Get the weather for a city",
        "input_schema": WEATHER_TOOL["function"]["parameters"],
    }]
    assert body["tool_choice"] == {"type": "auto"}


def test_sampling_params_are_dropped_and_limits_mapped():
    body = to_anthropic(
        {"messages": [{"role": "user", "content": "hi"}], "temperature": 0.2, "top_p": 0.9,
         "max_completion_tokens": 77, "stop": "END", "user": "u-1"},
        "claude-haiku-5-5", 1024,
    )
    assert "temperature" not in body and "top_p" not in body
    assert body["max_tokens"] == 77
    assert body["stop_sequences"] == ["END"]
    assert body["metadata"] == {"user_id": "u-1"}
    assert to_anthropic({"messages": [{"role": "user", "content": "hi"}]}, "m", 1024)["max_tokens"] == 1024


@pytest.mark.parametrize(
    ("choice", "model", "expected", "note"),
    [
        ("none", "claude-haiku-5-5", {"type": "none"}, False),
        ("required", "claude-haiku-5-5", {"type": "any"}, False),
        ({"type": "function", "function": {"name": "get_weather"}}, "claude-haiku-5-5",
         {"type": "tool", "name": "get_weather"}, False),
        # Sonnet/Opus 5.5 reject forced tool choice: auto + an instruction instead.
        ("required", "claude-sonnet-5-5", {"type": "auto"}, True),
        ({"type": "function", "function": {"name": "get_weather"}}, "claude-opus-5-5", {"type": "auto"}, True),
    ],
)
def test_tool_choice_mapping(choice, model, expected, note):
    body = to_anthropic(
        {"messages": [{"role": "user", "content": "hi"}], "tools": [WEATHER_TOOL], "tool_choice": choice},
        model, 1024,
    )
    assert body["tool_choice"] == expected
    assert ("calling" in body.get("system", "")) is note


def test_parallel_tool_calls_false_disables_parallel_use():
    body = to_anthropic(
        {"messages": [{"role": "user", "content": "hi"}], "tools": [WEATHER_TOOL], "parallel_tool_calls": False},
        "claude-haiku-5-5", 1024,
    )
    assert body["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}


def test_images_and_server_fallback():
    body = to_anthropic(
        {"messages": [{"role": "user", "content": [
            {"type": "text", "text": "What is this?"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            {"type": "image_url", "image_url": {"url": "https://example.com/a.jpg"}},
        ]}]},
        "claude-sonnet-5-5", 1024, server_fallback=True,
    )
    blocks = body["messages"][0]["content"]
    assert blocks[1] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}
    assert blocks[2] == {"type": "image", "source": {"type": "url", "url": "https://example.com/a.jpg"}}
    assert body["fallbacks"] == "default"
    # Haiku has no server-side fallback.
    assert "fallbacks" not in to_anthropic(
        {"messages": [{"role": "user", "content": "x"}]}, "claude-haiku-5-5", 1024, server_fallback=True)


def test_invalid_tool_arguments_are_rejected():
    msgs = [{"role": "user", "content": "x"}, {"role": "assistant", "tool_calls": [
        {"id": "t", "type": "function", "function": {"name": "f", "arguments": "{not json"}}]}]
    with pytest.raises(BadRequest):
        to_anthropic({"messages": msgs}, "claude-haiku-5-5", 1024)


def test_response_with_thinking_text_and_tool_use():
    msg = anthropic_message(
        [
            {"type": "thinking", "thinking": "", "signature": "x"},
            {"type": "text", "text": "Checking."},
            {"type": "tool_use", "id": "toolu_1", "name": "get_weather", "input": {"city": "Aalborg"}},
        ],
        stop_reason="tool_use",
    )
    out = from_anthropic(msg)
    choice = out["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["content"] == "Checking."
    assert choice["message"]["tool_calls"] == [{
        "id": "toolu_1", "type": "function",
        "function": {"name": "get_weather", "arguments": '{"city": "Aalborg"}'},
    }]
    assert out["usage"] == {"prompt_tokens": 20, "completion_tokens": 7, "total_tokens": 27}


def test_tool_only_response_has_null_content_and_refusal_maps_to_content_filter():
    only_tool = from_anthropic(anthropic_message(
        [{"type": "tool_use", "id": "t", "name": "f", "input": {}}], "tool_use"))
    assert only_tool["choices"][0]["message"]["content"] is None
    refused = from_anthropic(anthropic_message([], "refusal"))
    assert refused["choices"][0]["finish_reason"] == "content_filter"
    assert refused["choices"][0]["message"]["refusal"]


async def _events(raw):
    for e in raw:
        yield e["type"], json.dumps(e)


async def test_stream_translation_text_and_tool_call():
    chunks = [c async for c in translate_stream(_events(anthropic_text_and_tool_events()), want_usage=True)]
    deltas = [c["choices"][0]["delta"] for c in chunks if c["choices"]]
    assert deltas[0] == {"role": "assistant", "content": ""}
    assert "".join(d.get("content", "") for d in deltas) == "Let me check."
    tool_deltas = [d["tool_calls"][0] for d in deltas if "tool_calls" in d]
    assert tool_deltas[0] == {"index": 0, "id": "toolu_1", "type": "function",
                              "function": {"name": "get_weather", "arguments": ""}}
    assert "".join(t["function"]["arguments"] for t in tool_deltas) == '{"city": "Aarhus"}'
    finals = [c["choices"][0]["finish_reason"] for c in chunks if c["choices"]]
    assert finals[-1] == "tool_calls"
    assert chunks[-1]["usage"] == {"prompt_tokens": 15, "completion_tokens": 25, "total_tokens": 40}


async def test_stream_error_event_raises():
    events = [anthropic_text_and_tool_events()[0],
              {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}]
    with pytest.raises(ProviderError) as exc:
        [c async for c in translate_stream(_events(events), want_usage=False)]
    assert exc.value.retryable and exc.value.kind == "stream"


def _provider(**options):
    cfg = ProviderConfig(type="anthropic", base_url=ANTHROPIC, api_key_env="TEST_ANTHROPIC_KEY", options=options)
    return AnthropicProvider("anthropic", cfg, default_max_tokens=512)


@respx.mock
async def test_http_headers_and_body():
    route = respx.post(f"{ANTHROPIC}/v1/messages").mock(
        return_value=httpx.Response(200, json=anthropic_message([{"type": "text", "text": "ok"}])))
    out = await _provider().chat({"messages": [{"role": "user", "content": "hi"}]}, "claude-sonnet-5-5")
    assert out["choices"][0]["message"]["content"] == "ok"
    req = route.calls.last.request
    assert req.headers["x-api-key"] == "sk-ant-test"
    assert req.headers["anthropic-version"] == API_VERSION
    assert req.headers["anthropic-beta"] == "server-side-fallback-2026-07-01"
    sent = json.loads(req.content)
    assert sent["model"] == "claude-sonnet-5-5" and sent["max_tokens"] == 512


@respx.mock
@pytest.mark.parametrize(("status", "retryable", "client_status"),
                         [(529, True, 502), (500, True, 502), (429, True, 429), (400, False, 400), (401, False, 502)])
async def test_http_errors_are_classified(status, retryable, client_status):
    respx.post(f"{ANTHROPIC}/v1/messages").mock(return_value=httpx.Response(status, json={"type": "error"}))
    with pytest.raises(ProviderError) as exc:
        await _provider().chat({"messages": [{"role": "user", "content": "hi"}]}, "claude-haiku-5-5")
    assert exc.value.retryable is retryable
    assert exc.value.status_code == client_status


@respx.mock
async def test_connection_error_and_timeout_are_retryable():
    respx.post(f"{ANTHROPIC}/v1/messages").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(ProviderError) as exc:
        await _provider().chat({"messages": [{"role": "user", "content": "hi"}]}, "claude-haiku-5-5")
    assert exc.value.retryable and exc.value.kind == "connection"
    respx.post(f"{ANTHROPIC}/v1/messages").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ProviderError) as exc:
        await _provider().chat({"messages": [{"role": "user", "content": "hi"}]}, "claude-haiku-5-5")
    assert exc.value.kind == "timeout" and exc.value.status_code == 504


@respx.mock
async def test_http_stream():
    respx.post(f"{ANTHROPIC}/v1/messages").mock(return_value=httpx.Response(
        200, content=anthropic_sse(anthropic_text_and_tool_events()),
        headers={"content-type": "text/event-stream"}))
    chunks = [c async for c in _provider().stream(
        {"messages": [{"role": "user", "content": "hi"}], "tools": [WEATHER_TOOL]}, "claude-sonnet-5-5")]
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"


@pytest.mark.parametrize("model, effort, thinking, output_config", [
    ("claude-haiku-5-5", "none", {"type": "disabled"}, None),
    ("claude-sonnet-5-5", "none", None, {"effort": "low"}),
    ("claude-haiku-5-5", "high", None, {"effort": "high"}),
    ("claude-haiku-5-5", None, None, None),
])
def test_reasoning_effort(model, effort, thinking, output_config):
    req = {"messages": [{"role": "user", "content": "x"}]}
    if effort:
        req["reasoning_effort"] = effort
    body = to_anthropic(req, model, 1024)
    assert body.get("thinking") == thinking and body.get("output_config") == output_config

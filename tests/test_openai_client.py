"""Phase 1 acceptance: the official OpenAI Python client works against the
gateway with all three adapters, with and without streaming, including
tool calls. The gateway runs on a real localhost port; its upstream calls
go to *.test hosts that respx answers (the OpenAI client itself uses httpx2,
so respx doesn't touch it)."""

import json

import httpx
import openai
import pytest
import respx

from tests.conftest import (
    ANTHROPIC,
    OLLAMA,
    OPENAI,
    WEATHER_TOOL,
    anthropic_message,
    anthropic_sse,
    anthropic_text_and_tool_events,
    anthropic_text_events,
    ndjson,
    openai_sse,
)


@pytest.fixture
def oai(live_server):
    return openai.OpenAI(base_url=f"{live_server}/v1", api_key="relay-test", max_retries=0)


@pytest.fixture
def upstream():
    with respx.mock(assert_all_called=False) as mock:
        mock.route(host="127.0.0.1").pass_through()
        yield mock


def _openai_completion(content=None, tool_calls=None, finish="stop"):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"id": "chatcmpl-up", "object": "chat.completion", "created": 1, "model": "gpt-test",
            "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}


def _openai_chunk(delta, finish=None):
    return {"id": "chatcmpl-up", "object": "chat.completion.chunk", "created": 1, "model": "gpt-test",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def mock_text(upstream, adapter, text):
    if adapter == "anthropic":
        upstream.post(f"{ANTHROPIC}/v1/messages").mock(side_effect=lambda req: httpx.Response(
            200, content=anthropic_sse(anthropic_text_events(text)))
            if json.loads(req.content).get("stream")
            else httpx.Response(200, json=anthropic_message([{"type": "text", "text": text}])))
    elif adapter == "openai":
        upstream.post(f"{OPENAI}/chat/completions").mock(side_effect=lambda req: httpx.Response(
            200, content=openai_sse([_openai_chunk({"role": "assistant", "content": ""}),
                                     *[_openai_chunk({"content": w + " "}) for w in text.split()],
                                     _openai_chunk({}, "stop")]))
            if json.loads(req.content).get("stream")
            else httpx.Response(200, json=_openai_completion(text)))
    else:
        upstream.post(f"{OLLAMA}/api/chat").mock(side_effect=lambda req: httpx.Response(
            200, content=ndjson([*[{"model": "llama3.2", "message": {"role": "assistant", "content": w + " "},
                                    "done": False} for w in text.split()],
                                 {"model": "llama3.2", "message": {"role": "assistant", "content": ""},
                                  "done": True, "done_reason": "stop", "prompt_eval_count": 2, "eval_count": 2}]))
            if json.loads(req.content).get("stream")
            else httpx.Response(200, json={"model": "llama3.2", "done": True, "done_reason": "stop",
                                           "message": {"role": "assistant", "content": text},
                                           "prompt_eval_count": 2, "eval_count": 2}))


def mock_tool_call(upstream, adapter):
    if adapter == "anthropic":
        upstream.post(f"{ANTHROPIC}/v1/messages").mock(side_effect=lambda req: httpx.Response(
            200, content=anthropic_sse(anthropic_text_and_tool_events()))
            if json.loads(req.content).get("stream")
            else httpx.Response(200, json=anthropic_message([
                {"type": "tool_use", "id": "toolu_1", "name": "get_weather", "input": {"city": "Aarhus"}}],
                "tool_use")))
    elif adapter == "openai":
        call = {"id": "call_1", "type": "function",
                "function": {"name": "get_weather", "arguments": '{"city": "Aarhus"}'}}
        upstream.post(f"{OPENAI}/chat/completions").mock(side_effect=lambda req: httpx.Response(
            200, content=openai_sse([
                _openai_chunk({"role": "assistant", "content": None, "tool_calls": [
                    {"index": 0, "id": "call_1", "type": "function",
                     "function": {"name": "get_weather", "arguments": ""}}]}),
                _openai_chunk({"tool_calls": [{"index": 0, "function": {"arguments": '{"city": "Aarhus"}'}}]}),
                _openai_chunk({}, "tool_calls")]))
            if json.loads(req.content).get("stream")
            else httpx.Response(200, json=_openai_completion(None, [call], "tool_calls")))
    else:
        final = {"model": "llama3.2", "done": True, "done_reason": "stop", "prompt_eval_count": 2,
                 "eval_count": 2, "message": {"role": "assistant", "content": "",
                 "tool_calls": [{"function": {"name": "get_weather", "arguments": {"city": "Aarhus"}}}]}}
        upstream.post(f"{OLLAMA}/api/chat").mock(side_effect=lambda req: httpx.Response(
            200, content=ndjson([final])) if json.loads(req.content).get("stream")
            else httpx.Response(200, json=final))


ADAPTERS = {"anthropic": "smart", "openai": "oai", "ollama": "local"}


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_official_client_text(oai, upstream, adapter):
    mock_text(upstream, adapter, "Hej fra relay")
    resp = oai.chat.completions.create(model=ADAPTERS[adapter], messages=[{"role": "user", "content": "Hej"}])
    assert resp.choices[0].message.content.strip() == "Hej fra relay"
    assert resp.choices[0].finish_reason == "stop"
    assert resp.usage.total_tokens > 0


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_official_client_streaming(oai, upstream, adapter):
    mock_text(upstream, adapter, "Hej fra relay")
    stream = oai.chat.completions.create(
        model=ADAPTERS[adapter], messages=[{"role": "user", "content": "Hej"}], stream=True)
    text = "".join(c.choices[0].delta.content or "" for c in stream if c.choices)
    assert " ".join(text.split()) == "Hej fra relay"


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_official_client_tool_calls(oai, upstream, adapter):
    mock_tool_call(upstream, adapter)
    resp = oai.chat.completions.create(
        model=ADAPTERS[adapter], messages=[{"role": "user", "content": "Vejret i Aarhus?"}], tools=[WEATHER_TOOL])
    call = resp.choices[0].message.tool_calls[0]
    assert resp.choices[0].finish_reason == "tool_calls"
    assert call.function.name == "get_weather"
    assert json.loads(call.function.arguments) == {"city": "Aarhus"}


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_official_client_streamed_tool_calls(oai, upstream, adapter):
    mock_tool_call(upstream, adapter)
    stream = oai.chat.completions.create(
        model=ADAPTERS[adapter], messages=[{"role": "user", "content": "Vejret i Aarhus?"}],
        tools=[WEATHER_TOOL], stream=True)
    name, args, finish = None, "", None
    for c in stream:
        if not c.choices:
            continue
        for tc in c.choices[0].delta.tool_calls or []:
            name = tc.function.name or name
            args += tc.function.arguments or ""
        finish = c.choices[0].finish_reason or finish
    assert name == "get_weather" and json.loads(args) == {"city": "Aarhus"} and finish == "tool_calls"


def test_official_client_errors(oai, upstream):
    with pytest.raises(openai.NotFoundError):
        oai.chat.completions.create(model="nope", messages=[{"role": "user", "content": "x"}])
    upstream.post(f"{ANTHROPIC}/v1/messages").mock(return_value=httpx.Response(400, json={"error": "bad"}))
    with pytest.raises(openai.BadRequestError):
        oai.chat.completions.create(model="smart", messages=[{"role": "user", "content": "x"}])


def test_official_client_models(oai):
    ids = {m.id for m in oai.models.list()}
    assert {"smart", "fast", "local", "echo", "anthropic/claude-sonnet-5-5"} <= ids

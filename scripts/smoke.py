"""Smoke test with the official OpenAI client against a running gateway.

    uv run uvicorn relay.app:app --port 8000
    uv run python scripts/smoke.py smart fast local

Calls real providers for real-provider aliases (costs money); `echo` is free.
"""

import json
import os
import sys

import openai

TOOL = {"type": "function", "function": {
    "name": "get_weather", "description": "Get the weather for a city",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}

client = openai.OpenAI(base_url=os.environ.get("RELAY_URL", "http://localhost:8000/v1"),
                       api_key=os.environ.get("RELAY_KEY", "unused"))

for model in sys.argv[1:] or ["echo"]:
    print(f"== {model}")
    r = client.chat.completions.create(model=model, max_tokens=100,
                                       messages=[{"role": "user", "content": "Sig hej på dansk i én sætning."}])
    print("text:  ", r.choices[0].message.content, r.usage)
    s = client.chat.completions.create(model=model, max_tokens=100, stream=True,
                                       messages=[{"role": "user", "content": "Tæl fra 1 til 5."}])
    print("stream:", "".join(c.choices[0].delta.content or "" for c in s if c.choices))
    t = client.chat.completions.create(model=model, max_tokens=300, tools=[TOOL],
                                       messages=[{"role": "user", "content": "Hvordan er vejret i Aarhus?"}])
    calls = t.choices[0].message.tool_calls or []
    print("tools: ", t.choices[0].finish_reason, [(c.function.name, json.loads(c.function.arguments)) for c in calls])

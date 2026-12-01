"""Contract test for the Claude provider without network access.

A mock HTTP transport captures the exact request the Anthropic SDK sends and
replays a recorded-shape SSE stream, so this checks (1) request construction:
model, effort, caching, eager tool streaming, server-side fallback beta, and
(2) our stream parsing: text deltas, tool_use assembly, usage, errors.
"""

from __future__ import annotations

import asyncio
import json

import anthropic
import httpx2
import pytest

from app.agent.tools import TOOLS
from app.llm.anthropic_provider import AnthropicProvider, history_safe_content
from app.llm.base import LLMError


def sse(events: list[tuple[str, dict]]) -> bytes:
    return "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events).encode()


STREAM = [
    ("message_start", {"type": "message_start", "message": {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [],
        "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 1200, "output_tokens": 1, "cache_read_input_tokens": 3000,
                  "cache_creation_input_tokens": 0}}}),
    ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
    ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Let me "}}),
    ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "check."}}),
    ("content_block_stop", {"type": "content_block_stop", "index": 0}),
    ("content_block_start", {"type": "content_block_start", "index": 1, "content_block": {
        "type": "tool_use", "id": "toolu_1", "name": "verify_identity", "input": {}}}),
    ("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {
        "type": "input_json_delta", "partial_json": "{\"email\": \"maya.chen@example.com\", "}}),
    ("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {
        "type": "input_json_delta", "partial_json": "\"pin\": \"4821\"}"}}),
    ("content_block_stop", {"type": "content_block_stop", "index": 1}),
    ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                       "usage": {"output_tokens": 42}}),
    ("message_stop", {"type": "message_stop"}),
]


def make(handler) -> AnthropicProvider:
    p = AnthropicProvider("sk-test", first_token_timeout=5, total_timeout=10)
    p.client = anthropic.AsyncAnthropic(
        api_key="sk-test", base_url="https://api.anthropic.test", max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)))
    return p


async def collect(p: AnthropicProvider, model="claude-opus-5-5"):
    out = []
    async for ev in p.stream(model=model, system="SYS", messages=[{"role": "user", "content": "hi"}],
                             tools=TOOLS, max_tokens=1000, effort="low"):
        out.append(ev)
    return out


def test_request_shape_and_stream_parsing():
    seen = {}

    def handler(req: httpx2.Request):
        seen["url"] = str(req.url)
        seen["headers"] = dict(req.headers)
        seen["body"] = json.loads(req.content)
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=sse(STREAM))

    evs = asyncio.run(collect(make(handler)))
    body = seen["body"]
    assert body["model"] == "claude-opus-5-5" and body["stream"] is True
    assert body["output_config"] == {"effort": "low"}
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in seen["headers"].get("anthropic-beta", "")
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert body["cache_control"] == {"type": "ephemeral"}
    assert all(t["eager_input_streaming"] is True for t in body["tools"])
    assert "thinking" not in body  # Opus 5.5: adaptive thinking is implicit

    texts = "".join(e["text"] for e in evs if e["type"] == "text")
    assert texts == "Let me check."
    assert any(e["type"] == "tool_start" and e["name"] == "verify_identity" for e in evs)
    final = evs[-1]["message"]
    assert final.stop_reason == "tool_use"
    tool = [b for b in final.content if b["type"] == "tool_use"][0]
    assert tool["input"] == {"email": "maya.chen@example.com", "pin": "4821"}
    assert final.usage.output_tokens == 42 and final.usage.cache_read_input_tokens == 3000
    assert final.ttft_ms is not None


def test_haiku_has_no_server_fallback_param():
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        seen["beta"] = req.headers.get("anthropic-beta", "")
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=sse(STREAM))

    asyncio.run(collect(make(handler), model="claude-haiku-5-5"))
    assert "fallbacks" not in seen["body"] and "server-side-fallback" not in seen["beta"]


@pytest.mark.parametrize("status,kind,retryable", [(429, "rate_limit", True), (529, "overloaded", True),
                                                   (500, "server", True), (401, "auth", False),
                                                   (400, "bad_request", False)])
def test_error_mapping(status, kind, retryable):
    def handler(req):
        return httpx2.Response(status, headers={"retry-after": "2"},
                               json={"type": "error", "error": {"type": "x", "message": "boom"}})

    with pytest.raises(LLMError) as ei:
        asyncio.run(collect(make(handler)))
    assert ei.value.kind == kind and ei.value.retryable is retryable
    if status == 429:
        assert ei.value.retry_after == 2.0


def test_fallback_echo_rule():
    blocks = [{"type": "thinking", "thinking": "", "signature": "s"}, {"type": "text", "text": "Partial"},
              {"type": "fallback", "from": {"model": "a"}, "to": {"model": "b"}},
              {"type": "thinking", "thinking": "", "signature": "t"}, {"type": "text", "text": "rest"}]
    out = history_safe_content(blocks)
    assert [b["type"] for b in out] == ["text", "fallback", "thinking", "text"]

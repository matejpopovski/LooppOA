"""Claude API provider (official `anthropic` SDK, async + streaming)."""

from __future__ import annotations

import asyncio
import time
from typing import Any, AsyncIterator, Literal

import anthropic
from pydantic import BaseModel, Field

from app.llm.base import FinalMessage, LLMError, Usage

# Models that accept server-side refusal fallbacks (`fallbacks: "default"`).
# Haiku 5.5 has no server-side fallback, so it is called without the parameter.
SERVER_FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-opus-5"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class Verdict(BaseModel):
    verdict: Literal["grounded", "partially_grounded", "ungrounded", "no_claims"]
    unsupported_claims: list[str] = Field(default_factory=list)
    notes: str = ""


VERIFIER_SYSTEM = """You are a strict fact-checker for a customer-support assistant.
You receive EVIDENCE (policy passages and backend tool results) and the assistant's ANSWER.
List every factual claim in the ANSWER about policies, prices, limits, timeframes, eligibility,
account data or actions taken, and check each against the EVIDENCE only - not general knowledge.
- "grounded": every such claim is supported by the evidence.
- "partially_grounded": a minor claim is unsupported but the core answer is supported.
- "ungrounded": a core claim (amount, eligibility, deadline, action taken) is unsupported or contradicted.
- "no_claims": the answer makes no factual claims (greeting, clarifying question, refusal).
Quote each unsupported claim briefly in unsupported_claims."""


def _map_error(e: Exception) -> LLMError:
    # Most specific first: APITimeoutError subclasses APIConnectionError.
    if isinstance(e, anthropic.RateLimitError):
        ra = e.response.headers.get("retry-after") if e.response is not None else None
        return LLMError("rate_limit", "Claude API rate limit (429)", True, float(ra) if ra else None)
    if isinstance(e, anthropic.APITimeoutError):
        return LLMError("timeout", "Claude API request timed out", True)
    if isinstance(e, anthropic.APIConnectionError):
        return LLMError("connection", "Could not reach the Claude API", True)
    if isinstance(e, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return LLMError("auth", "Claude API key rejected", False)
    if isinstance(e, anthropic.BadRequestError):
        return LLMError("bad_request", f"Claude API rejected the request: {e.message}", False)
    if isinstance(e, anthropic.APIStatusError):
        if e.status_code == 529:
            return LLMError("overloaded", "Claude API overloaded (529)", True)
        if e.status_code >= 500:
            return LLMError("server", f"Claude API server error ({e.status_code})", True)
        return LLMError("bad_request", f"Claude API error ({e.status_code}): {e.message}", False)
    return LLMError("server", f"Unexpected LLM error: {e!r}", True)


def _usage(u: Any) -> Usage:
    return Usage(
        input_tokens=getattr(u, "input_tokens", 0) or 0,
        output_tokens=getattr(u, "output_tokens", 0) or 0,
        cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
        cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
    )


def history_safe_content(blocks: list[dict]) -> list[dict]:
    """Make an assistant turn safe to echo back.

    After a mid-output server-side fallback, thinking / tool_use blocks that appear
    before the final `fallback` block must be omitted, while the `fallback` block
    itself stays where it appeared (per the refusal-fallback echo rules).
    """
    idx = max((i for i, b in enumerate(blocks) if b.get("type") == "fallback"), default=-1)
    if idx < 0:
        return blocks
    drop = {"thinking", "redacted_thinking", "tool_use"}
    return [b for i, b in enumerate(blocks) if i >= idx or b.get("type") not in drop]


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, api_key: str | None, first_token_timeout: float, total_timeout: float):
        # SDK retries are kept low (1): the orchestrator owns retry/backoff and
        # model fallback so every attempt is visible in the trace.
        self.client = anthropic.AsyncAnthropic(
            api_key=api_key,
            max_retries=1,
            timeout=anthropic.Timeout(total_timeout, connect=5.0),
        )
        self.first_token_timeout = first_token_timeout

    async def stream(self, *, model: str, system: str, messages: list[dict], tools: list[dict],
                     max_tokens: int, effort: str) -> AsyncIterator[dict[str, Any]]:
        kwargs: dict[str, Any] = dict(
            model=model,
            max_tokens=max_tokens,
            # Frozen system prompt + deterministic tool list => stable cacheable prefix.
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=messages,
            tools=[{**t, "eager_input_streaming": True} for t in tools],
            output_config={"effort": effort},
            cache_control={"type": "ephemeral"},  # auto-cache the growing conversation too
        )
        t0 = time.perf_counter()
        ttft = None
        try:
            if model in SERVER_FALLBACK_MODELS:
                ctx = self.client.beta.messages.stream(betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
            else:
                ctx = self.client.messages.stream(**kwargs)
            async with ctx as stream:
                it = stream.__aiter__()
                first = True
                while True:
                    try:
                        if first:
                            # Upstream hangs before the first byte are the common failure
                            # mode; don't wait the full request timeout for them.
                            event = await asyncio.wait_for(it.__anext__(), self.first_token_timeout)
                        else:
                            event = await it.__anext__()
                    except StopAsyncIteration:
                        break
                    except asyncio.TimeoutError as e:
                        raise LLMError("timeout", f"No response from {model} within {self.first_token_timeout:.0f}s", True) from e
                    first = False
                    if event.type == "text":
                        if ttft is None:
                            ttft = (time.perf_counter() - t0) * 1000
                        yield {"type": "text", "text": event.text}
                    elif event.type == "content_block_start" and event.content_block.type == "tool_use":
                        if ttft is None:
                            ttft = (time.perf_counter() - t0) * 1000
                        yield {"type": "tool_start", "name": event.content_block.name}
                final = await stream.get_final_message()
        except LLMError:
            raise
        except ValueError as e:
            # Eager input streaming: tool JSON the SDK could not parse at all.
            raise LLMError("bad_tool_json", f"Malformed tool input from model: {e}", True) from e
        except anthropic.APIError as e:
            raise _map_error(e) from e

        content = [b.model_dump(mode="json", exclude_none=True) for b in final.content]
        yield {
            "type": "final",
            "message": FinalMessage(
                content=history_safe_content(content),
                stop_reason=final.stop_reason or "end_turn",
                usage=_usage(final.usage),
                model=final.model or model,
                ttft_ms=ttft,
                request_id=getattr(final, "_request_id", None),
            ),
        }

    async def verify(self, *, model: str, answer: str, evidence: str, question: str) -> tuple[dict, FinalMessage]:
        t0 = time.perf_counter()
        try:
            resp = await self.client.messages.parse(
                model=model,
                max_tokens=2000,
                system=VERIFIER_SYSTEM,
                output_format=Verdict,
                output_config={"effort": "low"},
                messages=[{
                    "role": "user",
                    "content": f"<question>{question}</question>\n<evidence>\n{evidence}\n</evidence>\n<answer>{answer}</answer>",
                }],
            )
        except anthropic.APIError as e:
            raise _map_error(e) from e
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            out = {"verdict": "unknown", "unsupported_claims": [], "notes": "verifier returned no verdict"}
        else:
            out = resp.parsed_output.model_dump()
        meta = FinalMessage([], resp.stop_reason or "end_turn", _usage(resp.usage), resp.model or model,
                            ttft_ms=(time.perf_counter() - t0) * 1000)
        return out, meta

    async def summarize(self, *, model: str, transcript: str) -> tuple[str, FinalMessage]:
        try:
            resp = await self.client.messages.create(
                model=model,
                max_tokens=1500,
                output_config={"effort": "low"},
                system="Summarise this customer-support conversation for a colleague taking over. "
                       "Keep: who the customer is and whether identity was verified, plan/tier, contract "
                       "status, what they asked, what was answered, actions taken (with IDs), and open items. "
                       "Plain text, under 200 words.",
                messages=[{"role": "user", "content": transcript}],
            )
        except anthropic.APIError as e:
            raise _map_error(e) from e
        text = "".join(b.text for b in resp.content if b.type == "text")
        return text, FinalMessage([], resp.stop_reason or "end_turn", _usage(resp.usage), resp.model or model)

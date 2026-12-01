"""Provider-neutral contract between the orchestrator and an LLM backend."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Protocol


class LLMError(Exception):
    """Normalised upstream failure.

    kind: rate_limit | overloaded | timeout | connection | server | auth | bad_request | refusal
    retryable: whether the same request may succeed if retried / sent to a fallback model.
    """

    def __init__(self, kind: str, message: str, retryable: bool, retry_after: float | None = None,
                 simulated: bool = False):
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable
        self.retry_after = retry_after
        self.simulated = simulated


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_input_tokens += other.cache_read_input_tokens
        self.cache_creation_input_tokens += other.cache_creation_input_tokens

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class FinalMessage:
    content: list[dict]  # API-shaped content blocks, safe to append to history
    stop_reason: str
    usage: Usage
    model: str  # model that actually served (may differ after server-side fallback)
    ttft_ms: float | None = None
    request_id: str | None = None
    extra: dict = field(default_factory=dict)


class LLMProvider(Protocol):
    name: str

    def stream(self, *, model: str, system: str, messages: list[dict], tools: list[dict],
               max_tokens: int, effort: str) -> AsyncIterator[dict[str, Any]]:
        """Yield {"type": "text", "text": str} and {"type": "tool_start", "name": str}
        events, then exactly one {"type": "final", "message": FinalMessage}.
        Raise LLMError on upstream failure."""
        ...

    async def verify(self, *, model: str, answer: str, evidence: str, question: str) -> tuple[dict, FinalMessage]:
        """Grounding check. Returns ({verdict, unsupported_claims, notes}, call metadata)."""
        ...

    async def summarize(self, *, model: str, transcript: str) -> tuple[str, FinalMessage]:
        ...

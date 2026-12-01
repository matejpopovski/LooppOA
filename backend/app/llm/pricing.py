"""Estimated USD cost per call. Prices are $ per 1M tokens, first-party Claude API
list prices as of 2026-11. Cache writes are billed at 1.25x input (5-minute TTL).
These are estimates for the observability drawer, not billing records."""

from __future__ import annotations

from app.llm.base import Usage

# model: (input, output, cache_read)
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-fable-5-2": (8.00, 40.00, 0.20),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-opus-5": (5.00, 25.00, 0.50),
    "claude-opus-4-8": (5.00, 25.00, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-sonnet-5": (2.00, 10.00, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "mock-planner": (0.0, 0.0, 0.0),
}


def estimate_cost(model: str, u: Usage) -> float:
    if model.startswith("mock-"):
        return 0.0
    inp, out, cread = PRICES.get(model, PRICES["claude-opus-5-5"])
    cwrite = inp * 1.25
    return (
        u.input_tokens * inp
        + u.output_tokens * out
        + u.cache_read_input_tokens * cread
        + u.cache_creation_input_tokens * cwrite
    ) / 1_000_000

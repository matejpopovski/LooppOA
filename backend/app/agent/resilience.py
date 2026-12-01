"""Retry with backoff, per-tool circuit breakers and fault injection ("chaos")."""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from app.agent.backend_mock import ToolFailure


@dataclass
class ChaosConfig:
    """Fault injection, set per session from the UI's Resilience panel."""

    tool_failure_rate: float = 0.0  # probability each tool attempt fails transiently
    fail_tool: str | None = None  # this tool always fails (exercises breaker + escalation)
    slow_tools_ms: int = 0  # added latency per tool call
    llm_rate_limit: bool = False  # primary model's next calls get a simulated 429
    llm_timeout: bool = False  # primary model's next calls time out before first token

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class CircuitBreaker:
    """Opens after `threshold` consecutive failures; half-opens after `cooldown_s`."""

    threshold: int = 3
    cooldown_s: float = 30.0
    failures: int = 0
    opened_at: float | None = None

    def allow(self) -> bool:
        if self.opened_at is None:
            return True
        if time.monotonic() - self.opened_at >= self.cooldown_s:
            return True  # half-open: let one probe through
        return False

    def record(self, ok: bool) -> None:
        if ok:
            self.failures, self.opened_at = 0, None
        else:
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_at = time.monotonic()

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return "closed"
        return "half_open" if self.allow() else "open"


@dataclass
class RetryPolicy:
    attempts: int = 3
    base_delay_s: float = 0.25
    max_delay_s: float = 2.0
    timeout_s: float = 4.0

    def delay(self, attempt: int) -> float:
        # full jitter exponential backoff
        return random.uniform(0, min(self.max_delay_s, self.base_delay_s * 2 ** attempt))


class BreakerOpen(Exception):
    pass


@dataclass
class ToolRunner:
    chaos: ChaosConfig
    policy: RetryPolicy = field(default_factory=RetryPolicy)
    breakers: dict[str, CircuitBreaker] = field(default_factory=dict)

    async def run(self, name: str, fn: Callable[[], Awaitable[dict]],
                  on_retry: Callable[[int, str], Awaitable[None]]) -> tuple[dict, int]:
        """Run a tool with timeout + retries. Returns (result, attempts). Raises
        ToolFailure after exhausting retries or BreakerOpen if the breaker is open."""
        br = self.breakers.setdefault(name, CircuitBreaker())
        if not br.allow():
            raise BreakerOpen(f"{name} circuit open after {br.failures} consecutive failures")
        last = ""
        for attempt in range(self.policy.attempts):
            try:
                if self.chaos.slow_tools_ms:
                    await asyncio.sleep(self.chaos.slow_tools_ms / 1000)
                if self.chaos.fail_tool == name or random.random() < self.chaos.tool_failure_rate:
                    raise ToolFailure(f"{name}: upstream returned 503 (injected)")
                result = await asyncio.wait_for(fn(), self.policy.timeout_s)
                br.record(True)
                return result, attempt + 1
            except (ToolFailure, asyncio.TimeoutError) as e:
                last = str(e) or f"{name} timed out after {self.policy.timeout_s}s"
                br.record(False)
                if attempt + 1 < self.policy.attempts and br.allow():
                    await on_retry(attempt + 1, last)
                    await asyncio.sleep(self.policy.delay(attempt))
                else:
                    break
        raise ToolFailure(last)

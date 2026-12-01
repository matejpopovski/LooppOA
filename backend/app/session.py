"""In-process session store.

One session = one customer conversation, shared by the chat and voice channels.
It holds the Claude-format message history (append-only, so prompt caching and
thinking-block replay stay valid), the verified-identity state machine, a
UI-facing transcript, per-turn traces, and the session's own copy of the mock
backend so demo actions never leak between visitors.

Trade-off: in-memory means a single replica and sessions lost on restart. The
store is behind a tiny interface so swapping in Redis is mechanical.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field

from app.agent.backend_mock import MockBackend
from app.agent.resilience import ChaosConfig, CircuitBreaker, ToolRunner


@dataclass
class AccountState:
    verified_customer_id: str | None = None
    customer_name: str | None = None
    tier: str | None = None
    failed_verifications: int = 0
    subscription_checked: bool = False
    contract_checked: bool = False
    kb_tiers_consulted: set[str] = field(default_factory=set)
    locked: bool = False  # 3 failed verifications -> escalated, no further attempts

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["kb_tiers_consulted"] = sorted(self.kb_tiers_consulted)
        return d


@dataclass
class Session:
    id: str
    created: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    messages: list[dict] = field(default_factory=list)  # Claude API history
    summary: str | None = None  # set when old history was compacted
    transcript: list[dict] = field(default_factory=list)  # UI messages
    traces: list[dict] = field(default_factory=list)
    account: AccountState = field(default_factory=AccountState)
    chaos: ChaosConfig = field(default_factory=ChaosConfig)
    backend: MockBackend = field(default_factory=MockBackend)
    last_channel: str = "chat"
    active_task: asyncio.Task | None = None
    interrupt_text: str | None = None  # what the user actually heard before barging in
    pending_note: str | None = None  # platform-added text to carry into the next turn
    tickets: list[dict] = field(default_factory=list)

    def __post_init__(self):
        self.tools = ToolRunner(self.chaos)
        # Primary-model breaker: 2 consecutive retryable failures -> use the fallback for 30s.
        self.llm_breaker = CircuitBreaker(threshold=2, cooldown_s=30.0)

    def add_note(self, note: str) -> None:
        self.pending_note = f"{self.pending_note} {note}" if self.pending_note else note

    def public(self) -> dict:
        return {
            "session_id": self.id,
            "account": self.account.to_dict(),
            "chaos": self.chaos.to_dict(),
            "transcript": self.transcript,
            "traces": self.traces,
            "tickets": self.tickets,
            "summary": self.summary,
            "breakers": {k: v.state for k, v in self.tools.breakers.items()} | {"primary_llm": self.llm_breaker.state},
        }


class SessionStore:
    def __init__(self, ttl_s: int):
        self.ttl_s = ttl_s
        self._s: dict[str, Session] = {}

    def create(self) -> Session:
        self._gc()
        s = Session(id=uuid.uuid4().hex[:16])
        self._s[s.id] = s
        return s

    def get(self, sid: str | None) -> Session | None:
        s = self._s.get(sid or "")
        if s:
            s.last_seen = time.time()
        return s

    def get_or_create(self, sid: str | None) -> Session:
        return self.get(sid) or self.create()

    def _gc(self) -> None:
        now = time.time()
        for k in [k for k, v in self._s.items() if now - v.last_seen > self.ttl_s]:
            del self._s[k]

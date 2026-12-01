"""HTTP surface.

POST /api/chat                     -> text/event-stream of agent events for one turn
POST /api/sessions                 -> new session
GET  /api/sessions/{id}            -> transcript, account state, traces (rehydrate UI)
POST /api/sessions/{id}/interrupt  -> barge-in: cancel the running turn, record what was heard
PUT  /api/sessions/{id}/chaos      -> fault injection settings
GET  /api/health, /api/personas
Everything else is the static Next.js export (single origin in production).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.agent.orchestrator import Orchestrator
from app.config import get_settings
from app.rag.store import get_store
from app.session import SessionStore

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
for noisy in ("httpx", "huggingface_hub", "httpcore"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
log = logging.getLogger("app")

settings = get_settings()
store = get_store(settings)
sessions = SessionStore(settings.session_ttl_s)


def make_provider():
    if settings.resolved_provider == "anthropic":
        from app.llm.anthropic_provider import AnthropicProvider
        return AnthropicProvider(settings.anthropic_api_key, settings.llm_first_token_timeout_s,
                                 settings.llm_total_timeout_s)
    from app.llm.mock_provider import MockProvider
    # Label everything honestly in offline mode: no Claude model is being called.
    settings.agent_model, settings.fallback_model, settings.verifier_model = (
        "mock-planner", "mock-planner-fallback", "mock-verifier")
    return MockProvider()


provider = make_provider()
orchestrator = Orchestrator(settings, provider, store)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Load embedding/rerank models and index the KB before taking traffic.
    await asyncio.to_thread(store.ensure_ready)
    log.info("ready: provider=%s model=%s chunks=%d", provider.name, settings.agent_model, len(store.chunks))
    yield


app = FastAPI(title="Kestrel Support Agent", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
                   allow_methods=["*"], allow_headers=["*"])


class ChatIn(BaseModel):
    session_id: str | None = None
    message: str = Field(min_length=1, max_length=8000)
    channel: str = Field(default="chat", pattern="^(chat|voice)$")


class InterruptIn(BaseModel):
    spoken_text: str | None = None


class ChaosIn(BaseModel):
    tool_failure_rate: float = Field(default=0.0, ge=0, le=1)
    fail_tool: str | None = None
    slow_tools_ms: int = Field(default=0, ge=0, le=10000)
    llm_rate_limit: bool = False
    llm_timeout: bool = False


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


async def _cancel_active(sess) -> None:
    t = sess.active_task
    if t and not t.done():
        t.cancel()
        try:
            await t
        except (asyncio.CancelledError, Exception):
            pass


@app.post("/api/chat")
async def chat(body: ChatIn, request: Request):
    sess = sessions.get_or_create(body.session_id)
    # A new message while the agent is still talking is an implicit interruption.
    await _cancel_active(sess)
    queue: asyncio.Queue = asyncio.Queue()

    async def emit(event: str, data: dict) -> None:
        await queue.put((event, data))

    async def runner():
        try:
            await orchestrator.run_turn(sess, body.message.strip(), body.channel, emit)
        finally:
            await queue.put(None)

    task = asyncio.create_task(runner())
    sess.active_task = task

    async def stream():
        yield _sse("session", {"session_id": sess.id, "provider": provider.name, "model": settings.agent_model})
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"  # proxies drop idle SSE connections
                    continue
                if item is None:
                    break
                yield _sse(*item)
        finally:
            # Client went away (closed tab / aborted fetch): stop spending tokens.
            if not task.done():
                task.cancel()

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/sessions")
async def new_session():
    return sessions.create().public()


@app.get("/api/sessions/{sid}")
async def get_session(sid: str):
    s = sessions.get(sid)
    if not s:
        raise HTTPException(404, "session not found")
    return s.public()


@app.post("/api/sessions/{sid}/interrupt")
async def interrupt(sid: str, body: InterruptIn):
    s = sessions.get(sid)
    if not s:
        raise HTTPException(404, "session not found")
    running = bool(s.active_task and not s.active_task.done())
    if running:
        # Generation still in progress: cancel it; the orchestrator commits only what was heard.
        s.interrupt_text = body.spoken_text
        await _cancel_active(s)
        return {"interrupted": True, "mode": "generation"}
    last = s.transcript[-1] if s.transcript else None
    heard = (body.spoken_text or "").strip()
    if (body.spoken_text is not None and last and last["role"] == "assistant" and last["channel"] == "voice"
            and not last.get("interrupted") and len(heard) < len(last["text"].strip()) - 3):
        # Generation finished but TTS playback was cut off (the common voice case: text
        # streams faster than speech). History stays append-only: the model learns what
        # the customer actually heard via a note on the next turn.
        last["interrupted"], last["heard"] = True, heard
        s.add_note(f'the customer interrupted your last spoken reply; they only heard: "{heard}". '
                   "Treat the rest of that reply as not said.")
        return {"interrupted": True, "mode": "playback"}
    return {"interrupted": False, "mode": "none"}


@app.put("/api/sessions/{sid}/chaos")
async def set_chaos(sid: str, body: ChaosIn):
    s = sessions.get(sid)
    if not s:
        raise HTTPException(404, "session not found")
    for k, v in body.model_dump().items():
        setattr(s.chaos, k, v)  # mutate in place: the ToolRunner holds a reference
    if not body.fail_tool:
        s.tools.breakers.clear()
    if not (body.llm_rate_limit or body.llm_timeout):
        s.llm_breaker.record(True)  # chaos off: close the primary-model breaker immediately
    return s.chaos.to_dict()


@app.get("/api/health")
async def health():
    return {"ok": True, "provider": provider.name, "agent_model": settings.agent_model,
            "fallback_model": settings.fallback_model, "verifier_model": settings.verifier_model,
            "kb_chunks": len(store.chunks), "vector_db": "qdrant-cloud" if settings.qdrant_url else "qdrant-local",
            "thresholds": {"low": settings.confidence_low, "high": settings.confidence_high}}


@app.get("/api/personas")
async def personas():
    # Demo-only fixtures from the mock backend (fictional customers on example.com).
    return [
        {"name": "Maya Chen", "email": "maya.chen@example.com", "pin": "4821", "tier": "Pro monthly",
         "try": "I was charged last week and want a refund"},
        {"name": "Daniel Okafor", "email": "daniel.okafor@example.com", "pin": "7314", "tier": "Enterprise",
         "try": "We had an outage, INC-2026-0412. Can we get an SLA credit?"},
        {"name": "Liam Patel", "email": "liam.patel@example.com", "pin": "9902", "tier": "Pro annual (past due)",
         "try": "My card payment failed, can I get more time?"},
        {"name": "Sofia Rossi", "email": "sofia.rossi@example.com", "pin": "1157", "tier": "Free (Pro trial)",
         "try": "Can you extend my trial? We're waiting on a security review"},
    ]


# ---------------------------------------------------------------- static UI
if settings.static_dir.exists():
    app.mount("/_next", StaticFiles(directory=settings.static_dir / "_next"), name="next")

    @app.get("/{path:path}")
    async def spa(path: str):
        root = settings.static_dir.resolve()
        f = (root / path).resolve()
        if not f.is_relative_to(root):
            raise HTTPException(404)
        if path and f.is_file():
            return FileResponse(f)
        if (settings.static_dir / f"{path}.html").is_file():
            return FileResponse(settings.static_dir / f"{path}.html")
        return FileResponse(settings.static_dir / "index.html")

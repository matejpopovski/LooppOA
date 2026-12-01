"""The agent turn state machine.

    RECEIVED ─► INPUT_GUARD ─► ┌─► LLM_CALL ─► (tool_use?) ─► TOOL_EXEC ─┐
                               └──────────────────────────────────────────┘
                                         │ end_turn
                                         ▼
                                  VERIFY_GROUNDING ─► COMMIT ─► DONE
    failure paths:  LLM_CALL ─► retry/backoff ─► FALLBACK_MODEL ─► DEGRADED (extractive answer + ticket)
                    any state ─► INTERRUPTED (barge-in / new message) ─► COMMIT(partial)

The model drives tool selection (autonomous loop); the orchestrator owns
everything that must be deterministic: guards, retries, fallbacks, verification,
escalation, memory and tracing. Every transition is streamed to the UI as a
`step` event.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from app.agent.guardrails import build_evidence, check_input
from app.agent.prompts import CHAT_MODE_NOTE, VOICE_MODE_NOTE, system_prompt
from app.agent.tools import TOOL_LABELS, TOOLS, ToolExecutor
from app.config import Settings
from app.llm.base import FinalMessage, LLMError, LLMProvider, Usage
from app.llm.pricing import estimate_cost
from app.rag.store import PolicyStore
from app.session import Session

log = logging.getLogger(__name__)

Emit = Callable[[str, dict], Awaitable[None]]


class AllModelsFailed(Exception):
    def __init__(self, last: LLMError):
        super().__init__(str(last))
        self.last = last


def _now_ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 1)


def _trace_messages(messages: list[dict], limit: int = 1500) -> list[dict]:
    """Prompt trace for the drawer: truncate long blocks, hide thinking signatures."""
    out = []
    for m in messages:
        c = m["content"]
        if isinstance(c, str):
            out.append({"role": m["role"], "content": c[:limit]})
            continue
        blocks = []
        for b in c:
            t = b.get("type")
            if t in ("thinking", "redacted_thinking"):
                blocks.append({"type": t, "note": "[thinking block - replayed verbatim, not shown]"})
            elif t == "text":
                blocks.append({"type": "text", "text": b["text"][:limit]})
            elif t == "tool_result":
                content = b.get("content")
                s = content if isinstance(content, str) else json.dumps(content)
                blocks.append({"type": "tool_result", "tool_use_id": b["tool_use_id"],
                               "is_error": b.get("is_error", False), "content": s[:limit]})
            else:
                blocks.append({k: v for k, v in b.items() if k != "signature"})
        out.append({"role": m["role"], "content": blocks})
    return out


@dataclass
class Turn:
    session: Session
    user_text: str
    channel: str
    emit: Emit
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    t0: float = field(default_factory=time.perf_counter)
    started_at: float = field(default_factory=time.time)
    steps: list[dict] = field(default_factory=list)
    llm_calls: list[dict] = field(default_factory=list)
    msgs: list[dict] = field(default_factory=list)  # API messages produced this turn
    text: str = ""  # assistant text streamed to the user this turn
    evidence: list[dict] = field(default_factory=list)
    tool_results: list[tuple[str, dict]] = field(default_factory=list)
    retrievals: list[dict] = field(default_factory=list)
    escalations: list[dict] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    verification: dict | None = None
    ttft_ms: float | None = None
    degraded: bool = False
    model_used: str | None = None

    # ------------------------------------------------------------------ steps
    async def step(self, kind: str, name: str, label: str, status: str = "running", detail: str = "",
                   **meta) -> dict:
        s = {"id": uuid.uuid4().hex[:8], "kind": kind, "name": name, "label": label, "status": status,
             "detail": detail, "started_ms": _now_ms(self.t0), "latency_ms": None, "meta": meta}
        self.steps.append(s)
        await self.emit("step", _snap(s))
        return s

    async def update(self, s: dict, status: str, detail: str | None = None, **meta) -> None:
        s["status"] = status
        if detail is not None:
            s["detail"] = detail
        if status in ("done", "error", "skipped"):
            s["latency_ms"] = round(_now_ms(self.t0) - s["started_ms"], 1)
        s["meta"].update(meta)
        await self.emit("step", _snap(s))

    async def say(self, text: str) -> None:
        if self.ttft_ms is None and text.strip():
            self.ttft_ms = _now_ms(self.t0)
        self.text += text
        await self.emit("token", {"text": text})

    def record_llm(self, purpose: str, model: str, attempt: int, status: str, latency_ms: float,
                   final: FinalMessage | None = None, request: dict | None = None, error: str | None = None) -> dict:
        u = final.usage if final else Usage()
        rec = {
            "purpose": purpose, "model": final.model if final else model, "requested_model": model,
            "attempt": attempt, "status": status, "latency_ms": latency_ms,
            "ttft_ms": round(final.ttft_ms, 1) if final and final.ttft_ms else None,
            "usage": u.to_dict(), "cost_usd": round(estimate_cost(final.model if final else model, u), 6),
            "stop_reason": final.stop_reason if final else None, "error": error,
            "request_id": final.request_id if final else None,
        }
        if request is not None:
            rec["request"] = request
        if final is not None and final.content:
            rec["response"] = _trace_messages([{"role": "assistant", "content": final.content}])[0]["content"]
        self.llm_calls.append(rec)
        return rec

    def trace(self, interrupted: bool = False, error: str | None = None) -> dict:
        tot = Usage()
        cost = 0.0
        for c in self.llm_calls:
            tot.add(Usage(**c["usage"]))
            cost += c["cost_usd"]
        return {
            "turn_id": self.id, "channel": self.channel, "user_text": self.user_text,
            "started_at": self.started_at, "total_ms": _now_ms(self.t0), "ttft_ms": self.ttft_ms,
            "model": self.model_used, "steps": self.steps, "llm_calls": self.llm_calls,
            "retrievals": self.retrievals, "verification": self.verification, "flags": self.flags,
            "escalations": self.escalations, "degraded": self.degraded, "interrupted": interrupted,
            "error": error, "totals": {**tot.to_dict(), "cost_usd": round(cost, 6),
                                       "llm_calls": len(self.llm_calls),
                                       "tool_calls": sum(1 for s in self.steps if s["kind"] == "tool")},
        }


class Orchestrator:
    def __init__(self, settings: Settings, provider: LLMProvider, store: PolicyStore):
        self.s = settings
        self.llm = provider
        self.store = store

    # ================================================================ entry
    async def run_turn(self, session: Session, user_text: str, channel: str, emit: Emit) -> None:
        turn = Turn(session, user_text, channel, emit)
        await emit("turn_start", {"turn_id": turn.id, "channel": channel})
        try:
            await self._run(turn)
            self._commit(turn)
            await emit("trace", turn.trace())
            session.traces.append(turn.trace())
            await emit("done", {"turn_id": turn.id, "interrupted": False})
        except asyncio.CancelledError:
            self._commit_interrupted(turn)
            session.traces.append(turn.trace(interrupted=True))
            raise
        except Exception as e:  # last line of defence: never leave the UI hanging
            log.exception("turn failed")
            msg = "Sorry - something went wrong on my side. I've noted it; please try again in a moment."
            if not turn.text:
                await turn.say(msg)
            self._commit(turn, force_text=True)
            t = turn.trace(error=repr(e))
            session.traces.append(t)
            await emit("trace", t)
            await emit("error", {"message": str(e), "recoverable": True})
            await emit("done", {"turn_id": turn.id, "interrupted": False})

    # ================================================================ core
    async def _run(self, turn: Turn) -> None:
        sess = turn.session

        # ---- INPUT_GUARD -------------------------------------------------
        g = await turn.step("guard", "input_guard", "Checking message")
        chk = check_input(turn.user_text)
        turn.user_text = chk.text
        turn.flags += chk.flags + [f"redacted:{r}" for r in chk.redactions]
        await turn.update(g, "done", ", ".join(turn.flags) or "clean")

        await self._maybe_compact(turn)

        content = chk.text
        if sess.pending_note:
            content = f"(Support platform note: {sess.pending_note})\n\n{content}"
            sess.pending_note = None
        turn.msgs.append({"role": "user", "content": content})
        if turn.channel != sess.last_channel or (turn.channel == "voice" and not sess.messages):
            # Mid-conversation system message: switches reply style without touching the
            # cached system prompt, and tells the model the memory carries over.
            turn.msgs.append({"role": "system", "content": VOICE_MODE_NOTE if turn.channel == "voice" else CHAT_MODE_NOTE})
        sess.last_channel = turn.channel

        executor = ToolExecutor(sess, self.store)
        system = system_prompt()

        # ---- LLM <-> TOOLS loop -------------------------------------------
        for iteration in range(self.s.max_agent_iterations):
            try:
                final = await self._call_llm(turn, system, sess.messages + turn.msgs, iteration)
            except AllModelsFailed as e:
                await self._degraded_answer(turn, e.last)
                return
            turn.msgs.append({"role": "assistant", "content": final.content or [{"type": "text", "text": "…"}]})

            if final.stop_reason == "refusal":
                await turn.say("I'm not able to help with that request. If you need help with your Kestrel account, I'm happy to assist.")
                turn.flags.append("model_refusal")
                return
            if final.stop_reason == "pause_turn":
                continue
            tool_uses = [b for b in final.content if b.get("type") == "tool_use"]
            if not tool_uses:
                break
            if final.stop_reason == "max_tokens":
                # A truncated tool input parses as a partial object; never run it.
                results = [{"type": "tool_result", "tool_use_id": tu["id"], "is_error": True,
                            "content": "INVALID_INPUT: tool input was truncated; call the tool again."} for tu in tool_uses]
                turn.msgs.append({"role": "user", "content": results})
                continue

            results = []
            for tu in tool_uses:  # sequential: later calls may depend on state set by earlier ones
                results.append(await self._exec_tool(turn, executor, tu))
            turn.msgs.append({"role": "user", "content": results})
        else:
            await turn.say("\n\nI wasn't able to finish this automatically, so I'm passing it to a human colleague.")
            await self._auto_escalate(turn, "agent_iteration_limit", "Agent hit the tool-iteration limit.")
            return

        # ---- VERIFY_GROUNDING ---------------------------------------------
        await self._verify(turn)

        # Low-confidence retrieval that the model did not escalate: offer a human.
        if turn.retrievals and all(r["label"] == "low" for r in turn.retrievals) and not turn.escalations:
            await turn.emit("escalation_offer", {"reason": "low_retrieval_confidence"})
            turn.flags.append("low_confidence_offer")

    # ================================================================ LLM
    async def _call_llm(self, turn: Turn, system: str, messages: list[dict], iteration: int) -> FinalMessage:
        chaos = turn.session.chaos
        models = [self.s.agent_model]
        if self.s.fallback_model and self.s.fallback_model != self.s.agent_model:
            models.append(self.s.fallback_model)
        last: LLMError | None = None
        request_trace = {"system": system, "tools": [t["name"] for t in TOOLS],
                         "messages": _trace_messages(messages)}
        breaker = turn.session.llm_breaker
        for mi, model in enumerate(models):
            primary = mi == 0
            if primary and len(models) > 1 and not breaker.allow():
                # Primary recently failed repeatedly: go straight to the fallback until cooldown.
                await turn.step("fallback", "llm_breaker_open", f"Skipping {model}", "done",
                                f"circuit open ({breaker.failures} consecutive failures)")
                continue
            if mi > 0:
                await turn.step("fallback", "model_fallback", f"Falling back to {model}",
                                "done", f"{models[0]} unavailable: {last.kind if last else 'circuit open'}")
            for attempt in range(1, self.s.llm_max_attempts + 1):
                label = "Thinking" if iteration == 0 else "Reasoning over tool results"
                st = await turn.step("llm", model, label, detail=f"attempt {attempt}" if attempt > 1 else "")
                t_call = time.perf_counter()
                streamed = ""
                try:
                    # ---- fault injection (primary model only) ----
                    if mi == 0 and chaos.llm_rate_limit:
                        await asyncio.sleep(0.3)
                        raise LLMError("rate_limit", "429 rate_limit_error (injected)", True, retry_after=0.5, simulated=True)
                    if mi == 0 and chaos.llm_timeout:
                        await asyncio.sleep(1.5)
                        raise LLMError("timeout", "no first token within deadline (injected)", True, simulated=True)

                    final: FinalMessage | None = None
                    sep_needed = bool(turn.text) and not turn.text.endswith("\n")
                    async for ev in self.llm.stream(model=model, system=system, messages=messages, tools=TOOLS,
                                                    max_tokens=8000, effort=self.s.agent_effort):
                        if ev["type"] == "text":
                            if sep_needed and ev["text"].strip():
                                await turn.say("\n\n")
                                sep_needed = False
                            streamed += ev["text"]
                            await turn.say(ev["text"])
                        elif ev["type"] == "tool_start":
                            await turn.update(st, "running", f"planning → {ev['name']}")
                        elif ev["type"] == "final":
                            final = ev["message"]
                    assert final is not None
                    lat = round((time.perf_counter() - t_call) * 1000, 1)
                    rec = self.record(turn, "agent", model, attempt, "ok", lat, final, request_trace)
                    turn.model_used = final.model
                    if primary:
                        breaker.record(True)
                    u = final.usage
                    await turn.update(st, "done", f"{u.input_tokens + u.cache_read_input_tokens} in / "
                                      f"{u.output_tokens} out · ${rec['cost_usd']:.4f}",
                                      stop_reason=final.stop_reason, served_by=final.model)
                    return final
                except LLMError as e:
                    last = e
                    if primary and e.retryable:
                        breaker.record(False)
                    lat = round((time.perf_counter() - t_call) * 1000, 1)
                    self.record(turn, "agent", model, attempt, "error", lat, None, None, f"{e.kind}: {e}")
                    if streamed:
                        # Partial output from a failed attempt: retract it so the retry starts clean.
                        turn.text = turn.text[: len(turn.text) - len(streamed)]
                        await turn.emit("text_reset", {"text": turn.text})
                    await turn.update(st, "error", f"{e.kind}: {e}", simulated=e.simulated)
                    if not e.retryable:
                        break
                    if attempt < self.s.llm_max_attempts:
                        delay = e.retry_after if e.retry_after else min(4.0, 0.5 * 2 ** (attempt - 1)) + random.uniform(0, 0.3)
                        await turn.step("retry", "backoff", f"Retrying in {delay:.1f}s", "done", e.kind)
                        await asyncio.sleep(delay)
        raise AllModelsFailed(last or LLMError("server", "no models configured", False))

    def record(self, turn, purpose, model, attempt, status, lat, final, request, error=None):
        return turn.record_llm(purpose, model, attempt, status, lat, final, request, error)

    # ================================================================ tools
    async def _exec_tool(self, turn: Turn, executor: ToolExecutor, tu: dict) -> dict:
        name, args = tu["name"], tu.get("input")
        st = await turn.step("tool", name, TOOL_LABELS.get(name, name),
                             args=_redact_args(name, args))

        async def on_retry(attempt: int, err: str) -> None:
            await turn.update(st, "retry", f"retry {attempt}: {err}")

        out = await executor.run(name, args, on_retry)
        await turn.update(st, "error" if out.is_error else "done", out.detail, attempts=out.attempts,
                          result=_short(out.result))
        if out.retrieval:
            turn.retrievals.append(out.retrieval)
            shown = out.evidence if out.retrieval["label"] != "low" else []  # low: model gets no passages
            # Number passages per turn (not per search) so [n] citations stay unambiguous.
            base = len(turn.evidence)
            for i, p in enumerate(out.result.get("passages", [])):
                p["ref"] = base + i + 1
            turn.evidence.extend(shown)
            await turn.emit("citations", {"query": out.retrieval["query"], "label": out.retrieval["label"],
                                          "confidence": out.retrieval["confidence"], "sources": shown})
        if out.escalation:
            turn.escalations.append(out.escalation)
            await turn.emit("escalation", out.escalation)
        if not out.is_error:
            turn.tool_results.append((name, out.result))
        await turn.emit("state", turn.session.account.to_dict())
        return {"type": "tool_result", "tool_use_id": tu["id"], "is_error": out.is_error,
                "content": json.dumps(out.result, default=str)}

    # ================================================================ verify
    async def _verify(self, turn: Turn) -> None:
        if not self.s.verifier_enabled or not turn.text.strip():
            return
        if not turn.evidence and not turn.tool_results:
            turn.verification = {"verdict": "not_applicable", "unsupported_claims": [], "notes": "no evidence used"}
            await turn.emit("verification", turn.verification)
            return
        st = await turn.step("verify", "grounding_check", "Verifying answer against sources")
        evidence = build_evidence(turn.evidence, turn.tool_results)
        t = time.perf_counter()
        try:
            verdict, meta = await asyncio.wait_for(
                self.llm.verify(model=self.s.verifier_model, answer=turn.text, evidence=evidence,
                                question=turn.user_text), 20)
            self.record(turn, "verifier", self.s.verifier_model, 1, "ok", round((time.perf_counter() - t) * 1000, 1),
                        meta, {"evidence": evidence[:4000], "answer": turn.text[:2000]})
        except (LLMError, asyncio.TimeoutError) as e:
            turn.verification = {"verdict": "unavailable", "unsupported_claims": [], "notes": str(e) or "timeout"}
            await turn.update(st, "skipped", "verifier unavailable - answer not double-checked")
            await turn.emit("verification", turn.verification)
            return
        turn.verification = verdict
        v = verdict["verdict"]
        await turn.update(st, "done" if v in ("grounded", "no_claims") else "error",
                          v.replace("_", " ") + (f" · {len(verdict['unsupported_claims'])} unsupported" if verdict["unsupported_claims"] else ""))
        await turn.emit("verification", verdict)
        if v == "ungrounded" and not turn.escalations:
            await turn.say("\n\nNote: I couldn't fully verify part of that answer against Kestrel's policies, "
                           "so please treat it as unconfirmed - I've asked a human specialist to review it.")
            await self._auto_escalate(turn, "unverified_answer",
                                      f"Grounding check failed. Unsupported: {verdict['unsupported_claims']}")

    async def _auto_escalate(self, turn: Turn, reason: str, summary: str) -> None:
        sess = turn.session
        st = await turn.step("escalation", "auto_escalate", "Escalating to a human agent")
        t = sess.backend.create_ticket(sess.account.verified_customer_id, reason,
                                       f"{summary}\nLast customer message: {turn.user_text}", "normal")
        sess.tickets.append(t)
        turn.escalations.append(t)
        await turn.update(st, "done", f"ticket {t['ticket_id']}")
        await turn.emit("escalation", t)
        await turn.say(f" (Ticket {t['ticket_id']}, expected response {t['expected_response']}.)")

    # ================================================================ degraded
    async def _degraded_answer(self, turn: Turn, err: LLMError) -> None:
        """Every model failed: answer extractively from retrieval and open a ticket."""
        turn.degraded = True
        st = await turn.step("fallback", "degraded_mode", "AI service unavailable - extractive fallback",
                             detail=f"{err.kind}")
        if turn.text:
            turn.text = ""
            await turn.emit("text_reset", {"text": ""})
        try:
            r = await asyncio.to_thread(self.store.search, turn.user_text, turn.session.account.tier)
        except Exception:  # retrieval down too
            r = None
        await turn.update(st, "done", f"retrieval {'ok' if r else 'unavailable'}")
        lead = "I'm having trouble reaching my reasoning service right now"
        if r and r.label in ("high", "medium") and r.hits:
            h = r.hits[0]
            excerpt = re.split(r"(?<=[.!?])\s", h.body.replace("\n", " "))
            await turn.say(f"{lead}, but here is the most relevant policy I found ({h.title} > {h.section}): "
                           f"\"{' '.join(excerpt[:2])}\"")
            turn.evidence.extend([x.to_dict() for x in r.hits[:1]])
        else:
            await turn.say(f"{lead}.")
        await turn.say(" A human colleague will follow up so nothing gets lost.")
        await self._auto_escalate(turn, "llm_unavailable", f"LLM unavailable ({err.kind}); customer question pending.")

    # ================================================================ memory
    async def _maybe_compact(self, turn: Turn) -> None:
        sess = turn.session
        approx = len(json.dumps(sess.messages, default=str)) / 3.5
        if approx < self.s.history_token_budget:
            return
        st = await turn.step("memory", "compact", "Compacting conversation memory")
        transcript = "\n".join(f"{m['role']} ({m.get('channel', '')}): {m['text']}" for m in sess.transcript)
        try:
            summary, meta = await self.llm.summarize(model=self.s.verifier_model, transcript=transcript[-30000:])
            self.record(turn, "summarize", self.s.verifier_model, 1, "ok", 0, meta, None)
        except LLMError:
            summary = transcript[-3000:]
        acc = sess.account
        summary += (f"\n[Account state] verified={acc.verified_customer_id or 'no'} name={acc.customer_name} "
                    f"tier={acc.tier} contract_checked={acc.contract_checked}")
        sess.summary = summary
        # Start a fresh thread from the summary (append-only from here on).
        sess.messages = [
            {"role": "user", "content": f"[Summary of the earlier part of this conversation]\n{summary}"},
            {"role": "assistant", "content": "Thanks - I have the earlier context."},
        ]
        await turn.update(st, "done", f"~{int(approx)} tokens → summary")

    def _commit(self, turn: Turn, force_text: bool = False) -> None:
        sess = turn.session
        msgs = turn.msgs
        if force_text or not msgs or msgs[-1]["role"] != "assistant" or turn.degraded:
            # Keep history well-formed: user turn followed by a plain assistant reply.
            msgs = [m for m in msgs if m["role"] in ("user", "system")][:2]
            msgs = [msgs[0]] if msgs else [{"role": "user", "content": turn.user_text}]
            msgs.append({"role": "assistant", "content": turn.text or "…"})
        else:
            # Text the orchestrator appended after the model's reply (verification note,
            # ticket line) is carried into the next user message instead of editing the
            # assistant turn - history stays append-only.
            model_text = _assistant_text(msgs)
            if turn.text.startswith(model_text) and turn.text[len(model_text):].strip():
                sess.add_note(f'after your previous reply the platform added: "{turn.text[len(model_text):].strip()}"')
        sess.messages.extend(msgs)
        self._transcript(turn, interrupted=False)

    def _commit_interrupted(self, turn: Turn) -> None:
        sess = turn.session
        heard = sess.interrupt_text if sess.interrupt_text is not None else turn.text
        sess.interrupt_text = None
        done = [f"{n} → {json.dumps(r, default=str)[:200]}" for n, r in turn.tool_results if n == "execute_action" or n == "escalate_to_human"]
        note = (heard.strip() + " …") if heard.strip() else ""
        note += " [interrupted by the customer]"
        if done:
            note += " (Completed before the interruption: " + "; ".join(done) + ")"
        head = [m for m in turn.msgs if m["role"] in ("user", "system")][:2] or [{"role": "user", "content": turn.user_text}]
        if head[0]["role"] != "user":
            head = [{"role": "user", "content": turn.user_text}]
        sess.messages.extend(head + [{"role": "assistant", "content": note.strip()}])
        turn.text = heard
        self._transcript(turn, interrupted=True)

    def _transcript(self, turn: Turn, interrupted: bool) -> None:
        sess = turn.session
        sess.transcript.append({"id": f"{turn.id}-u", "role": "user", "text": turn.user_text,
                                "channel": turn.channel, "turn_id": turn.id})
        sess.transcript.append({
            "id": f"{turn.id}-a", "role": "assistant", "text": turn.text, "channel": turn.channel,
            "turn_id": turn.id, "interrupted": interrupted, "steps": turn.steps,
            "sources": turn.evidence, "verification": turn.verification, "escalations": turn.escalations,
            "degraded": turn.degraded,
        })


def _assistant_text(msgs: list[dict]) -> str:
    out = ""
    for m in msgs:
        if m["role"] != "assistant":
            continue
        c = m["content"]
        if isinstance(c, str):
            piece = c
        else:
            piece = "".join(b.get("text", "") for b in c if b.get("type") == "text")
        if piece.strip():
            out += ("\n\n" if out and not out.endswith("\n") else "") + piece
    return out


def _snap(step: dict) -> dict:
    """Events are serialized later by the SSE writer; send a snapshot, not the live dict."""
    return {**step, "meta": dict(step["meta"])}


def _redact_args(name: str, args) -> dict:
    if not isinstance(args, dict):
        return {}
    a = dict(args)
    if name == "verify_identity" and "pin" in a:
        a["pin"] = "••••"
    return a


def _short(result: dict) -> dict:
    s = json.dumps(result, default=str)
    return result if len(s) < 1200 else {"_truncated": s[:1200]}

"""End-to-end tests through the HTTP/SSE surface using the offline mock planner.

They exercise the real orchestrator, tool guards, retrieval, retries, fallbacks,
interruption and memory - only the LLM is replaced.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time

os.environ["LLM_PROVIDER"] = "mock"

import pytest
from fastapi.testclient import TestClient

from app.agent.tools import ToolExecutor
from app.main import app, sessions, store


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def turn(c, sid, msg, channel="chat"):
    evs, ev = [], None
    with c.stream("POST", "/api/chat", json={"session_id": sid, "message": msg, "channel": channel}) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                evs.append((ev, json.loads(line[6:])))
    sid = next(d for e, d in evs if e == "session")["session_id"]
    text = "".join(d["text"] for e, d in evs if e == "token")
    return sid, text, evs


def events(evs, name):
    return [d for e, d in evs if e == name]


def finished_steps(evs):
    return [(d["name"], d["status"]) for d in events(evs, "step") if d["status"] in ("done", "error", "skipped")]


def test_policy_question_is_grounded_and_cited(client):
    sid, text, evs = turn(client, None, "What is the refund window for annual plans?")
    assert "30" in text
    cites = events(evs, "citations")
    # the agent receives the top-4 passages; the governing policy must be among them
    assert cites and "refund-policy" in [x["doc_id"] for x in cites[0]["sources"]]
    assert events(evs, "verification")[0]["verdict"] == "grounded"
    tr = events(evs, "trace")[0]
    assert tr["totals"]["llm_calls"] >= 2 and tr["ttft_ms"] is not None


def test_full_refund_chain_across_chat_and_voice(client):
    sid, text, _ = turn(client, None, "I was charged last week and want a refund")
    assert "PIN" in text  # asks for identity first, reveals nothing
    sid, text, evs = turn(client, sid, "maya.chen@example.com 4821")
    names = [n for n, s in finished_steps(evs) if s == "done"]
    # tools chained in order by the loop
    order = [n for n in names if n in ("verify_identity", "get_subscription", "get_contract_status", "search_knowledge_base")]
    assert order == ["verify_identity", "get_subscription", "get_contract_status", "search_knowledge_base"]
    assert "$87.00" in text
    # confirm over VOICE: memory (verified identity, intent) carries across channels
    sid, text, evs = turn(client, sid, "yes please", channel="voice")
    assert "ACT-" in text
    s = sessions.get(sid)
    assert any(m["role"] == "system" and "voice" in m["content"] for m in s.messages)
    assert s.account.verified_customer_id == "cus_1001"
    assert [m["channel"] for m in s.transcript][-2:] == ["voice", "voice"]


def test_action_without_verification_is_blocked():
    s = sessions.create()
    ex = ToolExecutor(s, store)
    out = asyncio.run(ex.run("execute_action", {"customer_id": "cus_1001", "action": "issue_refund",
                                                 "params": {"amount": 87}, "user_confirmed": True},
                             lambda *a: asyncio.sleep(0)))
    assert out.is_error and out.result["error"] == "IDENTITY_NOT_VERIFIED"


def test_action_requires_full_chain_and_confirmation():
    s = sessions.create()
    ex = ToolExecutor(s, store)
    noop = lambda *a: asyncio.sleep(0)
    run = lambda n, a: asyncio.run(ex.run(n, a, noop))
    assert run("verify_identity", {"email": "maya.chen@example.com", "pin": "4821"}).result["verified"]
    act = {"customer_id": "cus_1001", "action": "issue_refund", "params": {"amount": 87}, "user_confirmed": True}
    assert run("execute_action", act).result["error"] == "PRECONDITION_FAILED"
    run("get_subscription", {"customer_id": "cus_1001"})
    run("get_contract_status", {"customer_id": "cus_1001"})
    assert "search_knowledge_base(tier='pro')" in run("execute_action", act).result["message"]
    run("search_knowledge_base", {"query": "refund window", "tier": "pro"})
    assert run("execute_action", {**act, "user_confirmed": False}).result["error"] == "CONFIRMATION_REQUIRED"
    # other customer's id is forbidden even after verification
    assert run("get_subscription", {"customer_id": "cus_1002"}).result["error"] == "FORBIDDEN"
    ok = run("execute_action", act)
    assert not ok.is_error and ok.result["status"] == "completed"


def test_backend_enforces_policy_even_if_model_is_wrong():
    s = sessions.create()
    ex = ToolExecutor(s, store)
    noop = lambda *a: asyncio.sleep(0)
    run = lambda n, a: asyncio.run(ex.run(n, a, noop))
    run("verify_identity", {"email": "daniel.okafor@example.com", "pin": "7314"})
    run("get_subscription", {"customer_id": "cus_1002"})
    run("get_contract_status", {"customer_id": "cus_1002"})
    run("search_knowledge_base", {"query": "enterprise refund", "tier": "enterprise"})
    out = run("execute_action", {"customer_id": "cus_1002", "action": "issue_refund",
                                  "params": {"amount": 1000}, "user_confirmed": True})
    assert out.result["error"] == "POLICY_DENIED"
    credit = run("execute_action", {"customer_id": "cus_1002", "action": "apply_service_credit",
                                     "params": {"incident_id": "INC-2026-0412"}, "user_confirmed": True})
    assert credit.result["credit_percent"] == 10  # 99.49% uptime -> 10% tier


def test_three_failed_verifications_lock_and_escalate(client):
    sid = None
    for _ in range(3):
        sid, text, evs = turn(client, sid, "refund please, my login is maya.chen@example.com 0000")
    assert sessions.get(sid).account.locked
    assert events(evs, "escalation")


def test_out_of_scope_offers_escalation(client):
    sid, text, evs = turn(client, None, "What's the weather like in Paris today?")
    assert events(evs, "citations")[0]["label"] == "low"
    assert events(evs, "escalation_offer")
    assert "can't find a policy" in text


def test_card_number_is_redacted_before_llm(client):
    sid, text, evs = turn(client, None, "my new card is 4242 4242 4242 4242 please update it")
    s = sessions.get(sid)
    sent = json.dumps(s.messages)
    assert "4242 4242 4242 4242" not in sent and "REDACTED CARD ****4242" in sent
    assert "redacted:payment_card" in events(evs, "trace")[0]["flags"]


def test_llm_rate_limit_falls_back_to_secondary_model(client):
    sid = client.post("/api/sessions").json()["session_id"]
    client.put(f"/api/sessions/{sid}/chaos", json={"llm_rate_limit": True})
    sid, text, evs = turn(client, sid, "What are your support hours?")
    calls = events(evs, "trace")[0]["llm_calls"]
    assert any(c["status"] == "error" and "rate_limit" in c["error"] for c in calls)
    from app.main import settings
    assert any(c["status"] == "ok" and c["requested_model"] == settings.fallback_model for c in calls)
    assert any(d["name"] == "model_fallback" for d in events(evs, "step"))
    assert "Monday" in text
    # second LLM call in the same turn skips the primary: breaker opened after 2 failures
    assert any(d["name"] == "llm_breaker_open" for d in events(evs, "step"))


def test_tool_failure_retries_then_escalates(client):
    sid = client.post("/api/sessions").json()["session_id"]
    client.put(f"/api/sessions/{sid}/chaos", json={"fail_tool": "get_subscription"})
    sid, text, evs = turn(client, sid, "I want a refund. maya.chen@example.com 4821")
    retries = [d for d in events(evs, "step") if d["name"] == "get_subscription" and d["status"] == "retry"]
    assert len(retries) == 2
    assert events(evs, "escalation")
    assert "isn't responding" in text


def test_all_models_down_gives_degraded_answer(client, monkeypatch):
    from app.main import orchestrator
    monkeypatch.setattr(orchestrator.s, "fallback_model", orchestrator.s.agent_model)  # no secondary
    sid = client.post("/api/sessions").json()["session_id"]
    client.put(f"/api/sessions/{sid}/chaos", json={"llm_timeout": True})
    sid, text, evs = turn(client, sid, "How do I add our VAT number to invoices?")
    tr = events(evs, "trace")[0]
    assert tr["degraded"] and events(evs, "escalation")
    assert "VAT" in text


def test_interrupt_records_only_what_was_heard(client):
    sid = client.post("/api/sessions").json()["session_id"]
    client.put(f"/api/sessions/{sid}/chaos", json={"slow_tools_ms": 3000})
    result = {}

    def run():
        result["r"] = turn(client, sid, "What is the API rate limit on the Pro plan?", channel="voice")

    th = threading.Thread(target=run)
    th.start()
    time.sleep(1.2)
    r = client.post(f"/api/sessions/{sid}/interrupt", json={"spoken_text": "Our Pro plan allows"})
    assert r.json()["interrupted"]
    th.join(10)
    s = sessions.get(sid)
    assert s.transcript[-1]["interrupted"] is True
    last = s.messages[-1]
    assert last["role"] == "assistant" and "interrupted by the customer" in last["content"]
    assert "Our Pro plan allows" in last["content"]
    # history stays well-formed for the next turn
    client.put(f"/api/sessions/{sid}/chaos", json={})
    sid, text, evs = turn(client, sid, "Sorry, go on: what is the API rate limit on the Pro plan?", channel="voice")
    srcs = [x for c in events(evs, "citations") for x in c["sources"]]
    assert any("Pro" in x["text"] and "600" in x["text"] for x in srcs)
    assert not sessions.get(sid).transcript[-1]["interrupted"]


def test_playback_interrupt_after_generation_finished(client):
    """Voice: text streams faster than speech, so barge-in usually lands after the turn ended."""
    sid, text, _ = turn(client, None, "What are your support hours?", channel="voice")
    heard = text[:40]
    r = client.post(f"/api/sessions/{sid}/interrupt", json={"spoken_text": heard}).json()
    assert r == {"interrupted": True, "mode": "playback"}
    s = sessions.get(sid)
    assert s.transcript[-1]["interrupted"] and s.transcript[-1]["heard"] == heard
    before = list(s.messages)
    sid, _, _ = turn(client, sid, "Do Pro customers get compensated for downtime?", channel="voice")
    # append-only: earlier history untouched; the heard-only note rides on the next user message
    assert s.messages[: len(before)] == before
    nxt = s.messages[len(before)]
    assert nxt["role"] == "user" and "only heard" in nxt["content"] and heard in nxt["content"]
    # a second interrupt with nothing playing is a no-op
    assert client.post(f"/api/sessions/{sid}/interrupt", json={"spoken_text": None}).json()["interrupted"] is False

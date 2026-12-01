"""Deterministic offline stand-in for Claude.

It speaks the same protocol as the real provider (streams text, emits tool_use
blocks, reads tool_result blocks), so the orchestrator, guards, retries, SSE
stream and UI all run unchanged without an API key. Used by the test suite and
as the demo's "offline mode". It is a rule-based planner, not a language model:
the real reasoning path is app/llm/anthropic_provider.py.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Any, AsyncIterator

from app.llm.base import FinalMessage, Usage

MODEL = "mock-planner"

INTENTS = [
    ("human", r"\b(human|real person|agent|representative|talk to (a|someone)|speak to)\b"),
    ("sla_credit", r"\b(sla|service credit|outage|downtime|uptime|INC-\d{4}-\d{4})\b"),
    ("refund", r"\b(refund|money back|charged twice|reimburse)\b"),
    ("cancel", r"\b(cancel|terminate|end (my|our) (plan|contract|subscription))\b"),
    ("reset_2fa", r"\b(2fa|two[- ]factor|authenticator|lost my phone)\b"),
    ("extend_trial", r"\b(trial)\b"),
    ("payment", r"\b(payment failed|past due|overdue|retry (the )?payment|card (was )?declined|grace)\b"),
    ("switch_annual", r"\b(annual|yearly)\b.*\b(switch|move|change)\b|\b(switch|move|change)\b.*\b(annual|yearly)\b"),
]
FIRST_PERSON = re.compile(r"\b(i|i'm|my|me|we|we're|our|us)\b", re.I)
ACCOUNT_INTENTS = {"sla_credit", "refund", "cancel", "reset_2fa", "extend_trial", "payment", "switch_annual"}
YES = re.compile(r"^\s*(yes|yeah|yep|sure|ok(ay)?|confirm(ed)?|go ahead|please do|do it)\b", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
PIN = re.compile(r"(?<!\d)(\d{4})(?!\d)")
INCIDENT = re.compile(r"INC-\d{4}-\d{4}", re.I)

ACTION_FOR = {"refund": "issue_refund", "sla_credit": "apply_service_credit", "cancel": "cancel_subscription",
              "reset_2fa": "reset_2fa", "extend_trial": "extend_trial", "payment": "extend_grace_period",
              "switch_annual": "switch_to_annual"}
QUERY_FOR = {"refund": "refund eligibility window", "sla_credit": "SLA service credit schedule and claims",
             "cancel": "cancellation and early termination", "reset_2fa": "two-factor authentication reset",
             "extend_trial": "trial extension", "payment": "failed payment grace period extension",
             "switch_annual": "switch from monthly to annual billing"}


def _intent(text: str) -> str | None:
    for name, pat in INTENTS:
        if re.search(pat, text, re.I):
            return name
    return None


def _text_of(m: dict) -> str:
    c = m["content"]
    if isinstance(c, str):
        return c
    return " ".join(b.get("text", "") for b in c if b.get("type") == "text")


class MockProvider:
    name = "mock"

    async def stream(self, *, model: str, system: str, messages: list[dict], tools: list[dict],
                     max_tokens: int, effort: str) -> AsyncIterator[dict[str, Any]]:
        plan = self._plan(messages)
        text, tool = plan
        out_blocks: list[dict] = []
        await asyncio.sleep(0.25)  # pretend time-to-first-token
        if text:
            for w in re.findall(r"\S+\s*", text):
                yield {"type": "text", "text": w}
                await asyncio.sleep(0.012)
            out_blocks.append({"type": "text", "text": text})
        if tool:
            yield {"type": "tool_start", "name": tool[0]}
            out_blocks.append({"type": "tool_use", "id": f"toolu_mock_{uuid.uuid4().hex[:12]}", "name": tool[0],
                               "input": tool[1]})
        usage = Usage(input_tokens=len(json.dumps(messages)) // 4 + len(system) // 4,
                      output_tokens=max(1, len(text) // 4 + (30 if tool else 0)))
        yield {"type": "final", "message": FinalMessage(out_blocks, "tool_use" if tool else "end_turn", usage, model,
                                                        ttft_ms=250)}

    # ------------------------------------------------------------------ planner
    def _plan(self, messages: list[dict]) -> tuple[str, tuple[str, dict] | None]:
        # Index tool calls/results across the whole history.
        calls: dict[str, tuple[str, dict]] = {}
        results: list[tuple[str, dict, dict, int]] = []  # name, input, result, message index
        last_user_idx = 0
        voice = False
        for i, m in enumerate(messages):
            if m["role"] == "system":
                voice = m["content"].startswith("The customer is now talking")
            if m["role"] == "assistant" and isinstance(m["content"], list):
                for b in m["content"]:
                    if b.get("type") == "tool_use":
                        calls[b["id"]] = (b["name"], b.get("input") or {})
            if m["role"] == "user":
                if isinstance(m["content"], str):
                    last_user_idx = i
                else:
                    for b in m["content"]:
                        if b.get("type") == "tool_result" and b["tool_use_id"] in calls:
                            name, inp = calls[b["tool_use_id"]]
                            try:
                                res = json.loads(b["content"])
                            except Exception:
                                res = {}
                            results.append((name, inp, res, i))
        user = re.sub(r"^\(Support platform note:.*?\)\n\n", "", _text_of(messages[last_user_idx]), flags=re.S)
        this_turn = [r for r in results if r[3] > last_user_idx]
        done = {r[0] for r in this_turn}

        def last(name, pred=lambda r: True):
            for r in reversed(results):
                if r[0] == name and pred(r):
                    return r
            return None

        ver = last("verify_identity", lambda r: r[2].get("verified"))
        cid = ver[2]["customer_id"] if ver else None
        sub = last("get_subscription", lambda r: r[1].get("customer_id") == cid) if cid else None
        tier = sub[2].get("tier") if sub else None
        con = last("get_contract_status", lambda r: r[1].get("customer_id") == cid) if cid else None

        # Intent: current message, or the most recent earlier one if this is "yes"/credentials.
        intent = _intent(user)
        if intent in ACCOUNT_INTENTS and not FIRST_PERSON.search(user) and not EMAIL.search(user):
            intent = None  # general policy question, not a request about their account
        confirmed = bool(YES.match(user))
        if intent is None:
            for m in reversed(messages[:last_user_idx]):
                if m["role"] == "user" and isinstance(m["content"], str):
                    intent = _intent(m["content"])
                    if intent:
                        break
            if intent and not (confirmed or EMAIL.search(user)):
                intent = _intent(user)  # new unrelated question

        cite = (lambda n: "") if voice else (lambda n: f" [{n}]")

        # 0) tool errors this turn
        for name, inp, res, _ in this_turn:
            if res.get("error") in ("TOOL_UNAVAILABLE",) and "escalate_to_human" not in done:
                return (f"Sorry, our {name.replace('_', ' ')} system isn't responding right now. "
                        "I'll pass this to a human colleague.",
                        ("escalate_to_human", {"reason": "tool_unavailable", "priority": "normal",
                                               "summary": f"{name} unavailable while handling: {user}"}))

        # 1) explicit human request
        if intent == "human":
            esc = next((r for r in this_turn if r[0] == "escalate_to_human"), None)
            if not esc:
                return ("Of course, I'll connect you with a person.",
                        ("escalate_to_human", {"reason": "customer_request", "priority": "normal",
                                               "summary": f"Customer asked for a human. Last message: {user}"}))
            t = esc[2]
            return (f"Done - ticket {t.get('ticket_id')} is open and a colleague will reply "
                    f"{t.get('expected_response')}. They'll have this conversation, so you won't need to repeat yourself.", None)

        # 2) credentials in the message
        email, pin = EMAIL.search(user), PIN.search(INCIDENT.sub("", EMAIL.sub("", user)))
        if email and pin and "verify_identity" not in done and not (ver and ver[1].get("email") == email.group(0)):
            return ("Thanks, let me verify that.", ("verify_identity", {"email": email.group(0), "pin": pin.group(1)}))
        vt = next((r for r in this_turn if r[0] == "verify_identity"), None)
        if vt and not vt[2].get("verified"):
            left = vt[2].get("attempts_remaining")
            if vt[2].get("next_step"):
                return ("I couldn't verify those details and have reached the limit of attempts, so I'm passing "
                        "this to our Trust & Safety team.",
                        ("escalate_to_human", {"reason": "verification_failed", "priority": "high",
                                               "summary": "3 failed identity verifications"}) if "escalate_to_human" not in done else None)
            return (f"I couldn't verify those details ({vt[2].get('reason')}). Please double-check the email and "
                    f"the 4-digit support PIN from Settings > Security ({left} attempts left).", None)

        # 3) account-specific intents
        if intent in ACCOUNT_INTENTS:
            if not cid:
                return ("I can help with that. First I need to verify your identity: what's the account email "
                        "and your 4-digit support PIN (Settings > Security)?", None)
            if not sub or (vt and "get_subscription" not in done):
                return ("", ("get_subscription", {"customer_id": cid}))
            if not con or "get_contract_status" not in done and vt:
                return ("", ("get_contract_status", {"customer_id": cid}))
            kb = next((r for r in this_turn if r[0] == "search_knowledge_base"), None)
            if not kb and not confirmed:
                return ("", ("search_knowledge_base", {"query": self._query(intent, sub[2]), "tier": tier}))
            if confirmed and "search_knowledge_base" not in done and not last("search_knowledge_base", lambda r: r[1].get("tier") == tier):
                return ("", ("search_knowledge_base", {"query": self._query(intent, sub[2]), "tier": tier}))
            action = ACTION_FOR[intent]
            params: dict = {}
            s = sub[2]
            if intent == "refund":
                params = {"amount": (s.get("last_charge") or {}).get("amount", 0), "reason": "within_window"}
            elif intent == "sla_credit":
                inc = INCIDENT.search(" ".join(_text_of(m) for m in messages if m["role"] == "user"))
                params = {"incident_id": inc.group(0).upper() if inc else "INC-2026-0412"}
            elif intent in ("extend_trial", "payment"):
                params = {"days": 7}
            act = next((r for r in this_turn if r[0] == "execute_action"), None)
            if act:
                res = act[2]
                if res.get("error") == "POLICY_DENIED":
                    if "escalate_to_human" not in done:
                        return (f"I'm not able to do that myself: {res['message']} I'll escalate it to the right team.",
                                ("escalate_to_human", {"reason": f"{intent}_needs_approval", "priority": "normal",
                                                       "summary": f"{action} denied by policy: {res['message']}"}))
                    t = next(r for r in this_turn if r[0] == "escalate_to_human")[2]
                    return (f"Ticket {t.get('ticket_id')} is open; expected response {t.get('expected_response')}.", None)
                if res.get("error"):
                    return (f"That didn't go through ({res.get('message')}).", None)
                details = ", ".join(f"{k.replace('_', ' ')}: {v}" for k, v in res.items()
                                    if k not in ("status", "action", "reference"))
                return (f"Done. Reference {res.get('reference')} - {details}.", None)
            if confirmed:
                return ("", ("execute_action", {"customer_id": cid, "action": action, "params": params,
                                                "user_confirmed": True}))
            kbres = kb[2] if kb else {}
            passage = (kbres.get("passages") or [{}])[0].get("text", "")
            first = " ".join(re.split(r"(?<=[.!?])\s", passage.replace("\n", " "))[:2])
            who = f"{ver[2]['name'].split()[0]}, you're" if ver else "You're"
            plan_desc = f"{tier.title()} {s.get('billing_interval') or ''}".strip()
            if intent == "refund":
                lc = s.get("last_charge") or {}
                ask = f"Your last charge was ${lc.get('amount', 0):.2f} on {lc.get('date')}. Shall I refund it to the original card?"
            elif intent == "sla_credit":
                ask = f"Shall I apply the service credit for incident {params['incident_id']}?"
            elif intent == "cancel":
                ask = "Shall I go ahead and cancel the renewal?" if tier != "enterprise" else \
                    "Shall I connect you with your Customer Success Manager to discuss it?"
            else:
                ask = f"Shall I go ahead with the {action.replace('_', ' ')}?"
            return (f"{who} verified on the {plan_desc} plan. Per our policy{cite(1)}: {first} {ask}", None)

        # 4) general policy question
        kb = next((r for r in this_turn if r[0] == "search_knowledge_base"), None)
        if re.fullmatch(r"\s*(hi|hello|hey|good (morning|afternoon|evening))[!. ]*", user, re.I):
            return ("Hi! I'm Kestrel's support assistant. I can answer policy questions or help with your account "
                    "- refunds, plan changes, SLA credits, 2FA and more. What can I do for you?", None)
        if not kb:
            return ("", ("search_knowledge_base", {"query": user, "tier": tier or "any"}))
        res = kb[2]
        if res.get("confidence_label") == "low" or not res.get("passages"):
            return ("I can only help with Kestrel accounts and support policies, and I can't find a policy that "
                    "covers that. Would you like me to connect you with a human colleague?", None)
        p = res["passages"][0]
        sents = re.split(r"(?<=[.!?])\s", p["text"].replace("\n", " "))
        body = " ".join(sents[:3])
        return (f"According to {p['source'].split(' > ')[0]}{cite(1)}: {body}", None)

    @staticmethod
    def _query(intent: str, sub: dict) -> str:
        tier, interval = sub.get("tier", ""), sub.get("billing_interval") or ""
        if intent == "refund":
            return f"refund window for {tier} {interval} plans"
        if intent == "cancel":
            return f"cancelling a {tier} {interval} plan" if tier != "enterprise" else "terminating an enterprise contract early"
        return QUERY_FOR[intent]

    async def verify(self, *, model: str, answer: str, evidence: str, question: str):
        def nums(t: str) -> set[float]:
            return {float(n.replace(",", "")) for n in re.findall(r"(?<![\w-])\d[\d,]*(?:\.\d+)?", t)}
        ev = nums(evidence) | {float(d) for d in re.findall(r"\d+", evidence)}
        missing = [str(n) for n in nums(answer) if n not in ev]
        verdict = "grounded" if not missing else "partially_grounded"
        await asyncio.sleep(0.15)
        return ({"verdict": verdict, "unsupported_claims": missing[:3], "notes": "mock numeric check"},
                FinalMessage([], "end_turn", Usage(len(evidence) // 4, 40), model, ttft_ms=150))

    async def summarize(self, *, model: str, transcript: str):
        return transcript[-1500:], FinalMessage([], "end_turn", Usage(len(transcript) // 4, 200), model)

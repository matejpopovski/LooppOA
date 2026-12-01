"""Tool definitions (Claude tool schemas) and their guarded execution.

The model decides *which* tool to call and when; this module decides whether the
call is *allowed*. Preconditions encode the support workflow as a state machine:

    verify_identity ──► get_subscription ──► get_contract_status ──► search_knowledge_base(tier)
           │                                                                    │
           └── 3 failures ──► locked + escalate                                 ▼
                                                              execute_action (user_confirmed=true)

Each guard returns a structured error the model can recover from
("PRECONDITION_FAILED: call get_subscription first"), so the loop stays
autonomous but cannot skip steps or act on an account it hasn't verified.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any

from app.agent.backend_mock import ACTIONS, PolicyViolation, ToolFailure
from app.agent.resilience import BreakerOpen
from app.rag.store import PolicyStore

TOOLS: list[dict] = [
    {
        "name": "verify_identity",
        "description": "Verify the customer's identity with their account email and 4-digit support PIN. "
                       "Required before any account-specific information is discussed or any tool that takes a "
                       "customer_id is used. Never guess or invent the PIN; ask the customer for it.",
        "input_schema": {
            "type": "object",
            "properties": {
                "email": {"type": "string", "description": "Account email address"},
                "pin": {"type": "string", "description": "4-digit support PIN from Settings > Security"},
            },
            "required": ["email", "pin"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_subscription",
        "description": "Look up the verified customer's subscription: tier (free/pro/enterprise), billing interval, "
                       "seats, status (active/past_due/trialing), last charge and renewal date.",
        "input_schema": {
            "type": "object",
            "properties": {"customer_id": {"type": "string"}},
            "required": ["customer_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_contract_status",
        "description": "Look up the verified customer's contract (MSA) status: term, end date, remaining value, SLA, "
                       "CSM. Self-serve plans return has_contract=false. Call after get_subscription.",
        "input_schema": {
            "type": "object",
            "properties": {"customer_id": {"type": "string"}},
            "required": ["customer_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "search_knowledge_base",
        "description": "Search Kestrel's official support policies. Returns passages with a confidence label. "
                       "Pass the customer's tier once known so only policies that apply to that tier are returned. "
                       "Use for every question about policies, pricing, limits, timeframes or eligibility; never "
                       "answer those from memory.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Self-contained search query"},
                "tier": {"type": "string", "enum": ["free", "pro", "enterprise", "any"]},
            },
            "required": ["query", "tier"],
            "additionalProperties": False,
        },
    },
    {
        "name": "execute_action",
        "description": "Perform an account action for the verified customer. Allowed only after identity, "
                       "subscription and contract were checked and the tier-specific policy was retrieved, and only "
                       "after the customer explicitly confirmed this exact action in their latest message. The "
                       "backend enforces policy and returns POLICY_DENIED with the reason if not allowed. Params: "
                       "issue_refund {amount, reason: 'within_window'|'duplicate_charge'}; apply_service_credit "
                       "{incident_id}; cancel_subscription {}; apply_retention_offer {percent<=20}; "
                       "switch_to_annual {}; extend_grace_period {days<=7}; retry_payment {}; reset_2fa {}; "
                       "extend_trial {days<=7}; temporary_rate_limit_increase {}.",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string"},
                "action": {"type": "string", "enum": ACTIONS},
                "params": {
                    "type": "object",
                    "properties": {
                        "amount": {"type": "number"},
                        "reason": {"type": "string"},
                        "incident_id": {"type": "string"},
                        "percent": {"type": "integer"},
                        "days": {"type": "integer"},
                    },
                    "additionalProperties": False,
                },
                "user_confirmed": {"type": "boolean", "description": "True only if the customer explicitly said yes to this action"},
            },
            "required": ["customer_id", "action", "params", "user_confirmed"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_human",
        "description": "Hand the conversation to a human agent by creating a ticket. Use when the customer asks "
                       "for a person, when a request is outside your permissions (Enterprise refunds, contract "
                       "termination, ETF waivers, approvals over limits), when policies do not answer the question "
                       "confidently, or when a backend system is unavailable.",
        "input_schema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "Short machine-readable reason, e.g. enterprise_refund"},
                "summary": {"type": "string", "description": "Summary so the human doesn't need to re-ask"},
                "priority": {"type": "string", "enum": ["low", "normal", "high", "urgent"]},
            },
            "required": ["reason", "summary", "priority"],
            "additionalProperties": False,
        },
    },
]

TOOL_LABELS = {
    "verify_identity": "Verifying identity",
    "get_subscription": "Checking subscription tier",
    "get_contract_status": "Checking contract status",
    "search_knowledge_base": "Searching support policies",
    "execute_action": "Executing account action",
    "escalate_to_human": "Escalating to a human agent",
}

_TOOL_NAMES = {t["name"] for t in TOOLS}


@dataclass
class ToolOutcome:
    result: dict
    is_error: bool = False
    attempts: int = 1
    detail: str = ""
    evidence: list[dict] = field(default_factory=list)  # KB passages for grounding
    retrieval: dict | None = None
    escalation: dict | None = None


def _validate(name: str, args: Any) -> str | None:
    """Validate model-produced input (eager streaming disables server-side validation)."""
    if name not in _TOOL_NAMES:
        return f"Unknown tool {name}"
    if not isinstance(args, dict):
        return "Tool input must be a JSON object"
    schema = next(t for t in TOOLS if t["name"] == name)["input_schema"]
    for req in schema["required"]:
        if req not in args:
            return f"Missing required field '{req}'"
    for k, v in args.items():
        spec = schema["properties"].get(k)
        if spec is None:
            return f"Unexpected field '{k}'"
        typ = spec.get("type")
        ok = {"string": isinstance(v, str), "boolean": isinstance(v, bool), "object": isinstance(v, dict),
              "number": isinstance(v, (int, float)), "integer": isinstance(v, int)}.get(typ, True)
        if not ok:
            return f"Field '{k}' must be {typ}"
        if "enum" in spec and v not in spec["enum"]:
            return f"Field '{k}' must be one of {spec['enum']}"
    return None


class ToolExecutor:
    def __init__(self, session, store: PolicyStore):
        self.s = session
        self.store = store

    def _need_verified(self, customer_id: str | None) -> str | None:
        acc = self.s.account
        if not acc.verified_customer_id:
            return "IDENTITY_NOT_VERIFIED: ask for the account email and 4-digit support PIN, then call verify_identity."
        if customer_id is not None and customer_id != acc.verified_customer_id:
            return "FORBIDDEN: customer_id does not match the verified customer for this conversation."
        return None

    async def run(self, name: str, args: Any, on_retry) -> ToolOutcome:
        err = _validate(name, args)
        if err:
            return ToolOutcome({"error": "INVALID_INPUT", "message": err}, True, detail=err)
        acc = self.s.account
        be = self.s.backend

        # ----------------------------------------------------- precondition guards
        if name == "verify_identity" and acc.locked:
            return ToolOutcome({"error": "LOCKED", "message": "Too many failed attempts; escalate to Trust & Safety."}, True,
                               detail="verification locked")
        if name in ("get_subscription", "get_contract_status", "execute_action"):
            g = self._need_verified(args.get("customer_id"))
            if g:
                return ToolOutcome({"error": g.split(":")[0], "message": g}, True, detail=g.split(":")[0])
        if name == "get_contract_status" and not acc.subscription_checked:
            m = "PRECONDITION_FAILED: call get_subscription first."
            return ToolOutcome({"error": "PRECONDITION_FAILED", "message": m}, True, detail=m)
        if name == "execute_action":
            missing = [s for s, ok in (("get_subscription", acc.subscription_checked),
                                       ("get_contract_status", acc.contract_checked),
                                       (f"search_knowledge_base(tier='{acc.tier}')", acc.tier in acc.kb_tiers_consulted))
                       if not ok]
            if missing:
                m = f"PRECONDITION_FAILED: first call {', '.join(missing)}."
                return ToolOutcome({"error": "PRECONDITION_FAILED", "message": m}, True, detail=m)
            if args.get("user_confirmed") is not True:
                m = "CONFIRMATION_REQUIRED: describe the action and its effect, and ask the customer to confirm."
                return ToolOutcome({"error": "CONFIRMATION_REQUIRED", "message": m}, True, detail=m)

        # ----------------------------------------------------- execution
        async def call() -> dict:
            if name == "verify_identity":
                return be.verify_identity(args["email"], args["pin"])
            if name == "get_subscription":
                return be.get_subscription(args["customer_id"])
            if name == "get_contract_status":
                return be.get_contract_status(args["customer_id"])
            if name == "search_knowledge_base":
                tier = args.get("tier") if args.get("tier") != "any" else None
                r = await asyncio.to_thread(self.store.search, args["query"], tier)
                return {"_retrieval": r}
            if name == "execute_action":
                return be.execute(args["customer_id"], args["action"], args.get("params") or {})
            if name == "escalate_to_human":
                return be.create_ticket(acc.verified_customer_id, args["reason"], args["summary"], args["priority"])
            raise AssertionError(name)

        try:
            result, attempts = await self.s.tools.run(name, call, on_retry)
        except PolicyViolation as e:
            return ToolOutcome({"error": "POLICY_DENIED", "message": str(e)}, True, detail=f"denied: {e}")
        except BreakerOpen as e:
            return ToolOutcome({"error": "TOOL_UNAVAILABLE", "message": f"{e}. Tell the customer this system is "
                                "temporarily unavailable and offer escalation."}, True, detail="circuit open")
        except ToolFailure as e:
            return ToolOutcome({"error": "TOOL_UNAVAILABLE", "message": f"{e} (after retries). Tell the customer and "
                                "offer to escalate to a human."}, True, attempts=self.s.tools.policy.attempts,
                               detail="failed after retries")

        # ----------------------------------------------------- state transitions
        out = ToolOutcome(result, attempts=attempts)
        if name == "verify_identity":
            if result.get("verified"):
                acc.verified_customer_id = result["customer_id"]
                acc.customer_name = result["name"]
                acc.failed_verifications = 0
                out.detail = f"verified {result['name']}"
            else:
                acc.failed_verifications += 1
                left = 3 - acc.failed_verifications
                if left <= 0:
                    acc.locked = True
                    result["next_step"] = "LOCKED: escalate to Trust & Safety with reason 'verification_failed'."
                else:
                    result["attempts_remaining"] = left
                out.is_error = False
                out.detail = f"not verified ({acc.failed_verifications}/3)"
        elif name == "get_subscription":
            acc.subscription_checked = True
            acc.tier = result["tier"]
            out.detail = f"{result['tier']} · {result.get('billing_interval') or 'no billing'} · {result['status']}"
        elif name == "get_contract_status":
            acc.contract_checked = True
            out.detail = (f"contract {result['contract_id']} active, {result['months_remaining']} mo left"
                          if result.get("has_contract") else "no contract (self-serve)")
        elif name == "search_knowledge_base":
            r = result["_retrieval"]
            tier = args.get("tier")
            if tier in ("free", "pro", "enterprise"):
                acc.kb_tiers_consulted.add(tier)
            passages = [h.to_dict() for h in r.hits]
            out.evidence = passages
            out.retrieval = {"query": args["query"], "tier": tier, "confidence": round(r.confidence, 3),
                             "label": r.label, "timings_ms": r.timings_ms, "hits": passages}
            guidance = {
                "high": "Answer from these passages and cite them as [1], [2].",
                "medium": "Passages are only partially relevant. Answer only what they explicitly state; otherwise ask a clarifying question or escalate.",
                "low": "NO_CONFIDENT_MATCH: no policy covers this. Do not answer from general knowledge. Say you can't confirm it from Kestrel's policies and offer escalation to a human (call escalate_to_human if the customer needs an answer).",
            }[r.label]
            out.result = {
                "confidence": round(r.confidence, 3),
                "confidence_label": r.label,
                "guidance": guidance,
                "passages": [] if r.label == "low" else [
                    {"ref": i + 1, "source": f"{p['title']} > {p['section']}", "text": p["text"], "score": p["score"]}
                    for i, p in enumerate(passages)
                ],
            }
            out.detail = f"{len(passages)} passages · confidence {r.confidence:.2f} ({r.label})"
        elif name == "execute_action":
            out.detail = f"{args['action']} → {result.get('reference')}"
        elif name == "escalate_to_human":
            self.s.tickets.append(result)
            out.escalation = result
            out.detail = f"ticket {result['ticket_id']}"
        return out


CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0

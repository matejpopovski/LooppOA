"""Simulated systems of record: identity, billing, contracts, status page, ticketing.

Dates are relative to "today" so the demo personas stay in the same situation
whenever the app is run (e.g. Maya is always 6 days past her last charge).
Business rules here mirror the policies in kb/ - the backend is the final
authority, so even a model that misreads a policy cannot issue an invalid refund.
"""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass, field
from datetime import date, timedelta


def _d(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


@dataclass
class Customer:
    customer_id: str
    name: str
    email: str
    pin: str
    company: str
    tier: str
    billing: str | None
    seats: int
    status: str
    last_charge: dict | None
    renewal_date: str | None
    workspace_id: str
    trial_ends: str | None = None
    sso_enforced: bool = False
    retention_offer_used: bool = False
    grace_extension_used: bool = False
    contract: dict | None = None
    actions: list = field(default_factory=list)


def _seed() -> dict[str, Customer]:
    cs = [
        Customer("cus_1001", "Maya Chen", "maya.chen@example.com", "4821", "Brightline Labs", "pro", "monthly",
                 3, "active", {"amount": 87.00, "date": _d(-6), "invoice": "INV-58213", "status": "paid"},
                 _d(24), "ws_brightline"),
        Customer("cus_1002", "Daniel Okafor", "daniel.okafor@example.com", "7314", "Northwind Freight", "enterprise",
                 "annual", 120, "active",
                 {"amount": 48000.00, "date": _d(-122), "invoice": "INV-55102", "status": "paid"}, _d(608),
                 "ws_northwind",
                 contract={"contract_id": "KES-ENT-2291", "term_months": 24, "start": _d(-487), "end": _d(243),
                           "status": "active", "annual_value": 48000.00, "sla_uptime": "99.95%",
                           "csm": "Priya Raman", "data_residency": "EU"}),
        Customer("cus_1003", "Sofia Rossi", "sofia.rossi@example.com", "1157", "Rossi Studio", "free", None, 2,
                 "trialing", None, None, "ws_rossi", trial_ends=_d(3)),
        Customer("cus_1004", "Liam Patel", "liam.patel@example.com", "9902", "Patel & Co", "pro", "annual", 12,
                 "past_due", {"amount": 3480.00, "date": _d(-5), "invoice": "INV-58877", "status": "failed"},
                 _d(-5), "ws_patelco"),
    ]
    return {c.customer_id: c for c in cs}


INCIDENTS = {
    "INC-2026-0412": {"date": _d(-13), "severity": "Sev 1", "summary": "Dashboards failed to load (EU region)",
                      "duration_minutes": 220, "affected_regions": ["EU"], "monthly_uptime_impact": "99.49%"},
    "INC-2026-0398": {"date": _d(-41), "severity": "Sev 2", "summary": "Export jobs delayed by up to 5 hours",
                      "duration_minutes": 300, "affected_regions": ["US", "EU"], "monthly_uptime_impact": "99.97%"},
}


class ToolFailure(Exception):
    """Transient backend failure (retryable)."""


class PolicyViolation(Exception):
    """The requested action is not allowed by policy (not retryable)."""


class MockBackend:
    def __init__(self):
        self.customers = _seed()
        self._ids = itertools.count(1)
        self.tickets: dict[str, dict] = {}

    def _ref(self, prefix: str) -> str:
        return f"{prefix}-{random.randint(10000, 99999)}{next(self._ids)}"

    # ------------------------------------------------------------- identity
    def verify_identity(self, email: str, pin: str) -> dict:
        email = email.strip().lower()
        for c in self.customers.values():
            if c.email == email:
                if c.pin == pin.strip():
                    return {"verified": True, "customer_id": c.customer_id, "name": c.name, "company": c.company}
                return {"verified": False, "reason": "PIN does not match the account email"}
        return {"verified": False, "reason": "No account found for that email"}

    def get(self, customer_id: str) -> Customer:
        if customer_id not in self.customers:
            raise PolicyViolation(f"Unknown customer_id {customer_id}")
        return self.customers[customer_id]

    # ------------------------------------------------------------- billing
    def get_subscription(self, customer_id: str) -> dict:
        c = self.get(customer_id)
        out = {"customer_id": c.customer_id, "tier": c.tier, "billing_interval": c.billing, "seats": c.seats,
               "status": c.status, "renewal_date": c.renewal_date, "last_charge": c.last_charge,
               "workspace_id": c.workspace_id, "retention_offer_used": c.retention_offer_used}
        if c.last_charge:
            out["days_since_last_charge"] = (date.today() - date.fromisoformat(c.last_charge["date"])).days
        if c.trial_ends:
            out["pro_trial_ends"] = c.trial_ends
        if c.status == "past_due":
            out["grace_period_ends"] = _d(-5 + 14)
        return out

    def get_contract_status(self, customer_id: str) -> dict:
        c = self.get(customer_id)
        if c.tier != "enterprise" or not c.contract:
            return {"customer_id": c.customer_id, "has_contract": False,
                    "note": "No MSA on file; plan is self-serve " + (f"{c.tier} {c.billing}" if c.billing else c.tier)}
        k = dict(c.contract)
        end = date.fromisoformat(k["end"])
        months_left = max(0, (end - date.today()).days // 30)
        k |= {"customer_id": c.customer_id, "has_contract": True, "months_remaining": months_left,
              "remaining_contract_value": round(k["annual_value"] / 12 * months_left, 2),
              "non_renewal_notice_deadline": (end - timedelta(days=60)).isoformat()}
        return k

    def get_incident(self, incident_id: str) -> dict | None:
        return INCIDENTS.get(incident_id.upper())

    # ------------------------------------------------------------- actions
    def execute(self, customer_id: str, action: str, params: dict) -> dict:
        c = self.get(customer_id)
        handler = getattr(self, f"_act_{action}", None)
        if handler is None:
            raise PolicyViolation(f"Unsupported action '{action}'")
        result = handler(c, params or {})
        ref = self._ref("ACT")
        record = {"action": action, "reference": ref, **result}
        c.actions.append(record)
        return {"status": "completed", **record}

    def _act_issue_refund(self, c: Customer, p: dict) -> dict:
        reason = p.get("reason", "")
        if c.tier == "free":
            raise PolicyViolation("Free accounts are never charged and are not eligible for refunds.")
        if not c.last_charge or c.last_charge["status"] != "paid":
            raise PolicyViolation("There is no paid charge on this account to refund.")
        amount = float(p.get("amount") or c.last_charge["amount"])
        if amount > c.last_charge["amount"]:
            raise PolicyViolation(f"Refund amount exceeds the last charge (${c.last_charge['amount']:.2f}).")
        if reason == "duplicate_charge":
            return {"refunded_amount": amount, "invoice": c.last_charge["invoice"], "eta": "5-10 business days"}
        if c.tier == "enterprise":
            raise PolicyViolation("Enterprise fees are governed by the MSA and cannot be refunded by support; escalate to the CSM and Billing.")
        days = (date.today() - date.fromisoformat(c.last_charge["date"])).days
        window = 14 if c.billing == "monthly" else 30
        if days > window:
            raise PolicyViolation(f"Charge is {days} days old; the {c.billing} refund window is {window} days.")
        if amount > 500:
            raise PolicyViolation("Refunds above $500 require Billing team approval; escalate.")
        return {"refunded_amount": amount, "invoice": c.last_charge["invoice"], "eta": "5-10 business days",
                "to": "original payment method"}

    def _act_apply_service_credit(self, c: Customer, p: dict) -> dict:
        if c.tier != "enterprise" or not c.contract or c.contract["status"] != "active":
            raise PolicyViolation("Service credits apply only to Enterprise customers with an active contract.")
        inc = self.get_incident(str(p.get("incident_id", "")))
        if not inc:
            raise PolicyViolation("Incident not found on the status page; escalate to the Reliability team.")
        if (date.today() - date.fromisoformat(inc["date"])).days > 60:
            raise PolicyViolation("Claim window (30 days after the month of the incident) has passed.")
        uptime = float(inc["monthly_uptime_impact"].rstrip("%"))
        pct = 0 if uptime >= 99.95 else 10 if uptime >= 99.0 else 25 if uptime >= 95.0 else 50
        if pct == 0:
            raise PolicyViolation(f"Monthly uptime was {uptime}% which meets the 99.95% SLA; no credit is due.")
        monthly_fee = c.contract["annual_value"] / 12
        return {"incident_id": p["incident_id"].upper(), "monthly_uptime": f"{uptime}%", "credit_percent": pct,
                "credit_amount": round(monthly_fee * pct / 100, 2), "applied_to": "next invoice"}

    def _act_cancel_subscription(self, c: Customer, p: dict) -> dict:
        if c.tier == "enterprise":
            raise PolicyViolation("Enterprise contracts cannot be cancelled by support; escalate to the CSM (ETF applies).")
        if c.tier == "free":
            raise PolicyViolation("Free accounts are closed by the owner in Settings > Account.")
        c.status = "cancelling"
        return {"effective": c.renewal_date, "access_until": c.renewal_date, "then": "moves to Free tier"}

    def _act_apply_retention_offer(self, c: Customer, p: dict) -> dict:
        if c.tier != "pro":
            raise PolicyViolation("Retention offers are only available for Pro customers.")
        if c.retention_offer_used:
            raise PolicyViolation("A retention offer was already used in the last 12 months.")
        pct = min(int(p.get("percent", 20)), 20)
        c.retention_offer_used = True
        return {"discount_percent": pct, "months": 3}

    def _act_switch_to_annual(self, c: Customer, p: dict) -> dict:
        if not (c.tier == "pro" and c.billing == "monthly"):
            raise PolicyViolation("Only Pro monthly plans can be switched to annual.")
        c.billing = "annual"
        return {"new_interval": "annual", "price_per_seat": 290, "seats": c.seats,
                "credit_for_unused_month": "applied to first annual charge"}

    def _act_extend_grace_period(self, c: Customer, p: dict) -> dict:
        if c.tier != "pro" or c.status != "past_due":
            raise PolicyViolation("Grace extensions apply to past-due Pro accounts only.")
        if c.grace_extension_used:
            raise PolicyViolation("This account already received its one-time grace extension.")
        days = min(int(p.get("days", 7)), 7)
        c.grace_extension_used = True
        return {"extended_by_days": days, "new_grace_end": _d(-5 + 14 + days)}

    def _act_retry_payment(self, c: Customer, p: dict) -> dict:
        if c.status != "past_due":
            raise PolicyViolation("Account is not past due.")
        c.status = "active"
        c.last_charge = {**c.last_charge, "status": "paid", "date": date.today().isoformat()}
        return {"charged": c.last_charge["amount"], "invoice": c.last_charge["invoice"], "result": "payment succeeded"}

    def _act_reset_2fa(self, c: Customer, p: dict) -> dict:
        if c.sso_enforced:
            raise PolicyViolation("Workspace enforces SAML SSO; the user must contact their IdP administrator.")
        return {"user_email": c.email, "effect": "2FA removed; new device enrolment required at next sign-in",
                "admins_notified": True}

    def _act_extend_trial(self, c: Customer, p: dict) -> dict:
        if not c.trial_ends:
            raise PolicyViolation("No active trial on this account.")
        days = min(int(p.get("days", 7)), 7)
        new_end = (date.fromisoformat(c.trial_ends) + timedelta(days=days)).isoformat()
        c.trial_ends = new_end
        return {"extended_by_days": days, "trial_ends": new_end}

    def _act_temporary_rate_limit_increase(self, c: Customer, p: dict) -> dict:
        if c.tier != "pro":
            raise PolicyViolation("Temporary increases are for Pro; Enterprise limits are changed by the CSM.")
        return {"new_limit_rpm": 1200, "expires": _d(7)}

    # ------------------------------------------------------------- tickets
    def create_ticket(self, customer_id: str | None, reason: str, summary: str, priority: str) -> dict:
        c = self.customers.get(customer_id) if customer_id else None
        eta = {"enterprise": "within 1 hour (24/7)", "pro": "within 1 business day"}.get(
            c.tier if c else "", "via the community forum / next available agent")
        tid = self._ref("TCK")
        t = {"ticket_id": tid, "reason": reason, "priority": priority, "summary": summary,
             "customer_id": customer_id, "expected_response": eta, "status": "open"}
        self.tickets[tid] = t
        return t


ACTIONS = [
    "issue_refund", "apply_service_credit", "cancel_subscription", "apply_retention_offer", "switch_to_annual",
    "extend_grace_period", "retry_payment", "reset_2fa", "extend_trial", "temporary_rate_limit_increase",
]

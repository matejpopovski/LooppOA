---
id: failed-payments
title: Failed Payments and Past-Due Accounts
tiers: pro, enterprise
category: billing
updated: 2026-08-02
---

# Failed Payments and Past-Due Accounts

## Retry schedule

When a Pro card payment fails, Kestrel retries the charge automatically on days 1, 3, 5, and 7 after the failure. The account owner receives an email after each failed attempt. During this period the account is marked **past due** but keeps full Pro access.

## Grace period and downgrade

If all retries fail, the account enters a **14-day grace period** that starts on the day of the original failure. At the end of the grace period, an unpaid Pro workspace is downgraded to the Free tier. Data above Free limits becomes read-only for 30 days and is then deleted.

## Restoring a past-due account

The customer can restore the account at any time during the grace period by updating the card in Settings → Billing; Kestrel then retries the outstanding invoice immediately. Support agents can trigger a manual payment retry once per day for a verified account owner, after the customer confirms that they have updated their payment method.

## Grace period extensions

A support agent may grant a one-time grace period extension of up to **7 additional days** for a Pro account. Further extensions, or any extension for Enterprise accounts, must be escalated to the Billing team.

## Enterprise overdue invoices

Enterprise invoices that are unpaid 30 days after the due date are handled by the Accounts Receivable team, not by support. Agents should confirm the invoice number and escalate.

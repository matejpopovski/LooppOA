---
id: security-and-2fa
title: Account Security, Passwords and Two-Factor Authentication
tiers: all
category: security
updated: 2026-10-10
---

# Account Security, Passwords and Two-Factor Authentication

## Identity verification before account changes

Before discussing billing details or changing anything on an account, support must verify the requester's identity. For chat and voice support, verification requires the **account email address and the 4-digit support PIN** shown in Settings → Security. Agents must never reveal account details, invoice amounts, or plan information before verification succeeds. After three failed verification attempts in one conversation, the agent must stop and escalate to the Trust & Safety team.

## Password resets

Support agents cannot see or set passwords. Customers reset their own password from the "Forgot password" link on the sign-in page, which emails a reset link valid for 30 minutes. If the customer no longer has access to the email address, the request must be escalated to Trust & Safety for manual ownership verification.

## Two-factor authentication (2FA) resets

If a verified account owner has lost their 2FA device and their backup codes, a support agent can issue a **2FA reset**. The reset removes the existing 2FA method and requires the user to enrol a new device at next sign-in. A 2FA reset is logged in the audit log and an email notification is sent to all account admins. 2FA resets for Enterprise workspaces that enforce SAML SSO are not possible through support; these users must contact their own identity-provider administrator.

## Suspicious activity

If a customer reports a login they don't recognise, the agent should advise them to reset their password immediately and enable 2FA, and should escalate to Trust & Safety with the reason "suspected_compromise". Agents must never ask for the customer's password, 2FA codes, or full card numbers.

## Audit logs

Pro and Enterprise workspaces have an audit log under Settings → Security → Audit log. Pro keeps 90 days of audit events; Enterprise keeps 1 year, exportable as CSV.

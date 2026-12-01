---
id: api-rate-limits
title: API Access and Rate Limits
tiers: all
category: technical
updated: 2026-10-05
---

# API Access and Rate Limits

## Rate limits by tier

| Tier | Requests per minute | Events ingested per month | Concurrent queries |
|------|---------------------|---------------------------|--------------------|
| Free | 60 | 1 million | 2 |
| Pro | 600 | 50 million | 10 |
| Enterprise | 6,000 (adjustable by contract) | Per contract | 50 |

When a limit is exceeded, the API returns HTTP 429 with a `Retry-After` header in seconds. Clients should back off exponentially and retry after the indicated time.

## Temporary limit increases

Pro customers can request a temporary rate-limit increase of up to 2× for a maximum of 7 days, for example during a product launch or a backfill. Support agents can approve one such increase per quarter for a verified Pro account. Permanent increases require an upgrade to Enterprise. Enterprise limit changes are handled by the customer's CSM.

## API keys

API keys are created in Settings → Developers. Keys can be scoped to read-only or read-write. Support agents can never view, create, or rotate API keys for a customer; if a key was leaked, the customer must revoke it themselves immediately and create a new one.

## Ingestion overages

Free accounts that exceed 1 million events in a month stop ingesting until the next month. Pro accounts that exceed 50 million events are billed $0.10 per additional 10,000 events, shown as a separate line on the next invoice.

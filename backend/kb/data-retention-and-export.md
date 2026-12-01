---
id: data-retention-and-export
title: Data Retention, Export and Deletion
tiers: all
category: data
updated: 2026-06-18
---

# Data Retention, Export and Deletion

## Retention by tier

| Tier | Event data retention | Audit log retention |
|------|----------------------|---------------------|
| Free | 30 days | Not available |
| Pro | 13 months | 90 days |
| Enterprise | Custom, up to 7 years | 1 year |

Data older than the retention period is deleted automatically on a rolling daily basis and cannot be recovered.

## Exporting data

All tiers can export dashboards as PNG or PDF. Pro and Enterprise customers can export raw event data as CSV or Parquet from Settings → Data → Export, up to 10 GB per export job. Enterprise customers can additionally configure a continuous export to their own Amazon S3, Google Cloud Storage, or Azure Blob bucket.

## Deletion requests (GDPR and CCPA)

An account owner can request deletion of all personal data for a specific end user by submitting a data subject request (DSR) in Settings → Privacy. Kestrel completes DSRs within 30 days. Support agents cannot delete data on a customer's behalf; they direct customers to the DSR form, or escalate to the Privacy team if the form is unavailable.

## Restoring deleted data

Deleted dashboards can be restored by the workspace admin from the Trash for 30 days. Raw event data deleted by retention rules, by a DSR, or by account closure cannot be restored, including by support.

## Data residency

Pro data is stored in the United States. Enterprise customers can choose US or EU (Frankfurt) residency at contract signing; residency cannot be changed mid-contract.

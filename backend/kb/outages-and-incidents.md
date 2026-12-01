---
id: outages-and-incidents
title: Outages, Incidents and Severity Levels
tiers: all
category: reliability
updated: 2026-08-20
---

# Outages, Incidents and Severity Levels

## Status page

Real-time service status and incident history are published at status.kestrel.example. Every incident receives an incident ID in the form `INC-YYYY-NNNN`, which customers need for SLA credit claims.

## Severity levels

| Severity | Definition | Example |
|----------|------------|---------|
| Sev 1 | Production service unavailable or data loss for many customers | Dashboards fail to load for all users |
| Sev 2 | Major feature degraded, workaround exists | Exports are delayed by more than 2 hours |
| Sev 3 | Minor issue affecting a small number of users | A single chart type renders incorrectly |

## Reporting an incident

Customers who believe they are affected by an outage that is not on the status page should report it to support with the workspace ID, the time the problem started, and any error messages. Enterprise customers can page the on-call team for Sev 1 issues through the phone line in their contract.

## Communication during incidents

During a Sev 1 incident, the status page is updated at least every 30 minutes. A public post-incident report is published within 5 business days for every Sev 1 incident.

## Compensation for outages

Only Enterprise customers are eligible for financial compensation for outages, through the service credit schedule in their SLA. Free and Pro customers are not eligible for credits or refunds because of outages.

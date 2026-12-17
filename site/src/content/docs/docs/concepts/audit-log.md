---
title: Audit log
description: Every incident, decision and outcome is recorded in a hash chain.
---

Sentinel records every incident, decision and outcome. Each entry stores the SHA-256 of the previous entry, so the entries form a chain. The dashboard's Audit tab verifies the chain.

## What it records

Events include `anomaly_detected`, `incident_created`, `report_generated`, `gate_evaluated`, `action_proposed`, `resolution_recorded`, `action_executed`, `action_failed`, `action_undone`, `outcome_recorded` and `suppression_created`. Each has an actor, system or human. Every decision needs an operator name, recorded in the resolution and the log.

## What it detects

The chain detects edits and deletions inside the log. It does not detect truncation of its tail. That needs an external anchor.

`sentinel copy-store` checks the chain after it copies a store.

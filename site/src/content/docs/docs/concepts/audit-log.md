---
title: Audit log
description: Every incident, decision and outcome is recorded in a hash chain.
---

Sentinel records every incident, decision and outcome. Each entry stores the SHA-256 of the previous entry, so the entries form a chain. The web app's Audit page verifies the chain.

## What it records

Events include `anomaly_detected`, `incident_created`, `report_generated`, `gate_evaluated`, `action_proposed`, `resolution_recorded`, `action_executed`, `action_failed`, `action_undone`, `outcome_recorded` and `suppression_created`. Each has an actor, system or human. Every decision needs an operator name, recorded in the resolution and the log.

## What it detects

The chain detects edits and deletions inside the log. It can't tell if the newest entries were removed, or rewritten with new hashes. To notice that, keep the latest hash somewhere else: the Audit page has a button to download it.

`sentinel copy-store` checks the chain after it copies a store.

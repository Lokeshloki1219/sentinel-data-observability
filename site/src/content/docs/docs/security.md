---
title: Security and operations
description: What Sentinel protects, and what you still need to put around it.
---

- **Action targets are allow-listed.** An action may only name a pipeline stage. LLM output is treated as untrusted data, and an off-list target is replaced by the incident's stage (and recorded in the audit log). Quarantine and restore are single transactions.
- **Operator identity.** Every decision needs an operator name, recorded in the resolution and the audit log.
- **The web app is local by default.** `sentinel web` listens on this computer only and opens with a private link. To share it, add an account for each person and serve it over HTTPS. Every account can approve actions; there are no roles. See the [web app guide](/sentinel-data-observability/docs/guides/web-app/).
- **Tamper-evident audit log.** Each entry stores the SHA-256 of the previous entry, and the Audit tab verifies the chain. It detects edits and deletions inside the log, not truncation of its tail. See the [audit log](/sentinel-data-observability/docs/concepts/audit-log/).
- **Contracts are trusted config.** Rules are pandas expressions, so review contract files like code. Only the data owner should edit them.
- **Warehouse access is read-only.** Give Sentinel a role that can only read the dbt models. Keep a URL with a password in `SENTINEL_WAREHOUSE_URL`, not on the command line. See the [dbt guide](/sentinel-data-observability/docs/guides/dbt/).
- **One writer at a time.** With the default DuckDB file, a single process writes. Don't run `seed_demo.py` or the evaluation against `data/sentinel.duckdb` while the web app has it open. The store reports a clear error if the file is locked.

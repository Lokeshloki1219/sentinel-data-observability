---
title: Changelog
description: What changed in each Sentinel release.
---

## v0.1 (Unreleased)

The first release. It has not been tagged yet.

**What Sentinel does**

- Watches the data and the jobs of a pipeline together, with rule-based and statistical checks driven by a per-dataset contract.
- Groups related symptoms into one incident and asks an LLM for a cause and a fix.
- Runs a fix only after a person approves it, and keeps an audit log you can verify.

**Adapters**

- Plain Python, with `observe_run`.
- dbt, with `sentinel observe-dbt`, on DuckDB, Postgres, Snowflake and BigQuery.
- Airflow 3, with one last task in the DAG. Approving a re-run clears the task.

**Storage**

- DuckDB by default. Postgres through `SENTINEL_DB_URL`, with `sentinel copy-store` to move history over.

**LLM providers**

- Claude by default. Gemini for development. Any OpenAI-style API: OpenAI, Azure, Groq, OpenRouter, Ollama and vLLM.

**Dashboard and governance**

- A dashboard with a health timeline, an incident feed, action previews and the audit log.
- Approval gates by risk and criticality, with typed confirmation where needed.
- A hash-chained audit log, and 30-day rules for "Not a problem".

**Samples**

- `sentinel try` runs the same loop on NYC 311 and the Wikimedia stream.

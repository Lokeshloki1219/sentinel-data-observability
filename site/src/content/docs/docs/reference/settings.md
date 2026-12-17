---
title: Settings
description: Every environment variable Sentinel reads.
---

Sentinel reads settings from the environment and from a `.env` file in its home folder. Copy `.env.example` to `.env` to start.

| Variable | What it does | Default |
|----------|--------------|---------|
| `SENTINEL_HOME` | Folder that holds `.env`, `data/`, memory and `contracts/`. Set it in the shell, not in `.env`. | the folder Sentinel runs from |
| `SENTINEL_LLM_PROVIDER` | Report provider: `claude`, `gemini` (development only), or an OpenAI-style API: `openai`, `azure`, `groq`, `openrouter`, `ollama`, `vllm`. | `claude` |
| `SENTINEL_LLM_MODEL` | Model for incident reports. Required for the OpenAI-style providers. | the provider's model |
| `SENTINEL_LLM_API_KEY` | Key for that provider (`--use-llm`, dashboard LLM reports). | the provider's own key |
| `SENTINEL_LLM_BASE_URL` | Another address for an OpenAI-style provider. Required for `azure`. | the provider's usual one |
| `ANTHROPIC_API_KEY` | Claude key, when `SENTINEL_LLM_API_KEY` is empty. | none |
| `ANTHROPIC_MODEL` | Claude model, when `SENTINEL_LLM_MODEL` is empty. | `claude-sonnet-4-6` |
| `GEMINI_API_KEY` | Gemini key, when `SENTINEL_LLM_API_KEY` is empty. | none |
| `GEMINI_MODEL` | Gemini model, when `SENTINEL_LLM_MODEL` is empty. | `gemini-3.5-flash-lite` |
| `OPENAI_API_KEY` | OpenAI key, when `SENTINEL_LLM_API_KEY` is empty. Used for `openai` at api.openai.com only. | none |
| `OPENAI_BASE_URL` | The OpenAI SDK's own address setting. Used for `openai` when `SENTINEL_LLM_BASE_URL` is empty. | none |
| `SLACK_WEBHOOK_URL` | Slack routing of high and critical incidents. | disabled |
| `SENTINEL_WEB_URL` | Where people reach the web app, such as `https://sentinel.example.com`. Slack alerts link to the incident there. Must start with `http://` or `https://`. | none (no link) |
| `SENTINEL_CONTRACTS_DIR` | Where `load_intent("<name>")` looks before the built-in contracts. | `contracts/` in the home folder |
| `SENTINEL_DB_URL` | Where Sentinel keeps its results: a DuckDB file (relative paths resolve from the home folder) or a `postgresql://` or `postgresql+psycopg://` URL. | `data/sentinel.duckdb` |
| `SENTINEL_WAREHOUSE_URL` | The warehouse for `sentinel observe-dbt` when `--warehouse` is left out. Keeps a password off the command line. | none |
| `SENTINEL_DBT_MAX_ROWS` | The most rows of one dbt model read into memory. A bigger model isn't measured (a low warning instead). | `5000000` |
| `SENTINEL_BIGQUERY_MAX_BYTES` | The most bytes one BigQuery model read may bill. A bigger model isn't read. | `10000000000` (10 GB) |
| `SENTINEL_DASHBOARD_PASSWORD` | Optional shared password for the dashboard. | disabled |
| `MEMORY_MAX_DISTANCE` | Drop retrieved past incidents farther than this. | `1.2` |
| `AIRFLOW_API_URL` | Airflow's REST API address. The Airflow adapter reads task states and clears a task on an approved re-run. | none |
| `AIRFLOW_USERNAME` | Airflow user for the REST API. | none |
| `AIRFLOW_PASSWORD` | Airflow password for the REST API. | none |
| `AIRFLOW_UI_URL` | Where the dashboard's incident links open Airflow's UI. | `AIRFLOW_API_URL` |
| `SOCRATA_APP_TOKEN` | Optional NYC Open Data app token (fewer throttled 311 requests). | none |
| `SENTINEL_WIKI_UA` | User-Agent for the Wikimedia stream. Add your contact details. | generic, no personal data |

See [AI providers](/sentinel-data-observability/docs/guides/ai-providers/) for how the `SENTINEL_LLM_*` settings combine.

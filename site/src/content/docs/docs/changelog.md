---
title: Changelog
description: What changed in each Sentinel release.
---

## v0.1.2

**Fixes**

- Installs on Python 3.13 and 3.14. Before, pip there answered "No matching distribution found for sentinel-observability". Sentinel now needs Python 3.11 or newer, and CI tests 3.11 to 3.14.
- Several threads that each open a store on the same DuckDB file now take turns. Before, all but one could fail with "write-write conflict".
- A different schema change on the next run opens its own incident. Before, it was filed under the open incident of the first change, with no new alert. The same broken schema still attaches to its incident.
- `observe_run` refuses a stage that is not a pandas DataFrame with a clear error, for example a Polars table: convert it with `.to_pandas()`.
- `sentinel observe-dbt` prints each problem with its own stage.

**Changes**

- On a dataset's first 10 runs, a shift in a column's median alerts only when it shows on two runs in a row. Unchanged data raised a false alert on 0.8% of those runs; now 0.1%. A lasting shift alerts one run later, and a one-day shift in those runs is not alerted. Other checks are unchanged.
- The dbt guide says to pass `--dbt-exit $LASTEXITCODE` in PowerShell.

## v0.1.1

**Fixes**

- A range in `expected_ranges` is now checked even when its column is not in `key_columns`. Before, such a range was silently skipped, as in the README's example contract.
- A re-run handler that answers `{"success": False}` instead of raising is now recorded as a failed action, not a success.
- `pip install "sentinel-observability[all]"` now includes the web app, so `sentinel web` works after it. Without the `web` extra, `sentinel web` says which extra to install.

## v0.1.0

The first release, on PyPI as `sentinel-observability`.

**What Sentinel does**

- Watches the data and the jobs of a pipeline together, with rule-based and statistical checks driven by a per-dataset contract.
- Groups related symptoms into one incident and asks an LLM for a cause and a fix.
- Runs a fix only after a person approves it, and keeps an audit log you can verify.

**Adapters**

- Plain Python, with `observe_run`.
- dbt, with `sentinel observe-dbt`, on DuckDB, Postgres, Snowflake and BigQuery. Snowflake and BigQuery are tested only against fake drivers, not live accounts.
- Airflow 3, with one last task in the DAG. Approving a re-run clears the task.

**Storage**

- DuckDB by default. Postgres through `SENTINEL_DB_URL`, with `sentinel copy-store` to move history over.

**LLM providers**

- Claude by default. Gemini for development. Any OpenAI-style API: OpenAI, Azure, Groq, OpenRouter, Ollama and vLLM.

**Dashboard and governance**

- A dashboard with a health timeline, an incident feed, action previews and the audit log.
- Approval gates by risk and criticality, with typed confirmation where needed.
- A hash-chained audit log, and 30-day rules for "Not a problem".

**Web app**

- `sentinel web`, a browser app with the screens built in. It needs the `web` extra and no Node.
- An incident list, incident pages with charts and the approval flow, the pipeline flow, the audit log and AI settings.
- Accounts put a name on every decision. With no accounts, a private link opens it. Fixes are approved one at a time.

**Samples**

- `sentinel try` runs the same loop on NYC 311 and the Wikimedia stream.

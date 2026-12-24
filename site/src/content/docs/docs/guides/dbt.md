---
title: dbt
description: Observe one dbt build with sentinel observe-dbt, on DuckDB, Postgres, Snowflake or BigQuery.
---

Run `sentinel observe-dbt` right after each build, from the dbt project folder:

```bash
dbt build --vars '{day: "2026-12-10"}'
sentinel observe-dbt --contract orders --warehouse warehouse.duckdb --day 2026-12-10 --dbt-exit $?
```

## What becomes what

- Every model, seed, snapshot and hook becomes a job. A skipped model counts as `upstream_failed`.
- Every test becomes a check.
- The tables of the models that built are read (read-only) as stages.

`--day` means the end of that day in the contract's `weekend_baseline_tz`, else UTC. Observing the same build twice does nothing.

## Pass the exit code

Pass `--dbt-exit $?` (in PowerShell, `--dbt-exit $LASTEXITCODE`: there `$?` is True or False, not a number). When dbt can't start (a parse error, exit 2), it writes no results and leaves the previous build's in `target/`. Sentinel then reads nothing and records the `dbt` job as failed. It does the same for results whose `invocation_id` is already recorded for another day.

From Python, call `sentinel.integrations.dbt.observe_dbt(...)`. It also takes `not_before` (the build's start time) to refuse older results.

## Warehouses

`--warehouse` is where dbt builds: a DuckDB file, or one of these URLs. Give Sentinel a role that can only read the models.

Put a URL with a password in `SENTINEL_WAREHOUSE_URL` (for example in `.env`) and leave `--warehouse` out. A command line is kept in shell history, shown in the process list, and printed in Airflow's task log.

| Warehouse | `--warehouse` | Install | Read-only access |
|---|---|---|---|
| DuckDB | `warehouse.duckdb` | (included) | opened read-only |
| Postgres | `postgresql://user:password@host/db` (the database dbt builds into) | `[postgres]` | a role with `SELECT` on the models' schemas; Sentinel's session is read-only too |
| Snowflake | `snowflake://user:password@account/database?warehouse=WH&role=READER` (other query keys go to `snowflake.connector.connect`) | `[snowflake]` | a role with `USAGE` and `SELECT` on the models |
| BigQuery | `bigquery://project?location=EU` (signs in with Google's default credentials) | `[bigquery]` | BigQuery Data Viewer and Job User |

All four are tested on live databases, Snowflake and BigQuery each on one real account. Please report what breaks on yours.

Each column is typed from its declared warehouse type. A column's type therefore doesn't change with its values, its NULLs or the computer's time zone, which would raise a false schema alarm.

## Big models

A model over `SENTINEL_DBT_MAX_ROWS` rows (or, on BigQuery, over `SENTINEL_BIGQUERY_MAX_BYTES` billed) isn't measured. It gets a low `sentinel_model_too_large.<model>` warning, and the rest of the build is recorded.

## Upgrading

Models observed from a DuckDB warehouse before this version get one schema alarm on their next build, because their columns are now typed consistently (for example `int32` to `Int64`, `datetime64[us, <your time zone>]` to `datetime64[us, UTC]`). Dismiss that one.

Options for the command are in the [CLI reference](/sentinel-data-observability/docs/reference/cli/#sentinel-observe-dbt).

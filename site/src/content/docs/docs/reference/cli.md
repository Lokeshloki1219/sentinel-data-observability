---
title: Command line
description: The sentinel command and its four subcommands.
---

```bash
sentinel <command> [options]
```

Sentinel keeps `.env`, `data/` and memory in `$SENTINEL_HOME`, else in the current folder. Run `sentinel --help` to list the commands.

## sentinel try

Run Sentinel on a public sample: `nyc311` (one run per complete NYC day) or `wiki_rc` (the Wikimedia live stream, one run per time window). Each dataset and period should get its own database through `SENTINEL_DB_URL`.

```bash
sentinel try nyc311 --from 2026-10-08 --to 2026-12-06
sentinel try wiki_rc --window 60 --minutes 30
```

| Option | Meaning | Default |
|---|---|---|
| `dataset` | `nyc311` or `wiki_rc` (required) | — |
| `--from` | `nyc311`: first day, `YYYY-MM-DD` | — |
| `--to` | `nyc311`: last day, inclusive | — |
| `--watch` | `nyc311`: check hourly for new complete or overdue days | off |
| `--window` | `wiki_rc`: window length in seconds | `60` |
| `--minutes` | `wiki_rc`: stop after this many minutes | run until stopped |
| `--llm` | Add an LLM report per new incident (costs a call each) | off |
| `--fault` | Inject a labelled test fault: `TYPE:COLUMN`, or `TYPE:COLUMN@STAGE` for a bug in a stage. Only the second stage takes `@` (`nyc311_typed` or `wiki_typed`). Test runs never mark a day as done. | none |
| `--report` | Print alerts per run and check, and write a CSV | off |

## sentinel observe-dbt

Observe one dbt build. Run it after `dbt build`, and pass `--dbt-exit $?`. See the [dbt guide](/sentinel-data-observability/docs/guides/dbt/).

```bash
sentinel observe-dbt --contract orders --warehouse warehouse.duckdb --day 2026-12-10 --dbt-exit $?
```

| Option | Meaning | Default |
|---|---|---|
| `--contract` | Contract name or `.yaml` path (required) | — |
| `--warehouse` | Where dbt builds: a DuckDB file, or a `postgresql://`, `snowflake://` or `bigquery://` URL. Put a URL with a password in `SENTINEL_WAREHOUSE_URL` instead. | `SENTINEL_WAREHOUSE_URL` |
| `--target` | dbt's target folder | `target` |
| `--day` | The day the build covers, `YYYY-MM-DD`; its end in the contract's time zone, else UTC | — |
| `--period-end` | End of the data the build covers, with a UTC offset, for example `2026-12-02T00:00:00-05:00` | — |
| `--dbt-exit` | dbt's exit code. Above 1 means dbt wrote no results. | none |
| `--llm` | Add an LLM report per new incident (costs a call each) | off |

Give exactly one of `--day` and `--period-end`. Give `--warehouse`, or set `SENTINEL_WAREHOUSE_URL`.

## sentinel dashboard

Open the dashboard. It needs the `dashboard` extra: `pip install "sentinel-observability[dashboard] @ git+https://github.com/Lokeshloki1219/sentinel-data-observability"`.

```bash
sentinel dashboard
```

The dashboard listens on this computer only. Any options you add go to `streamlit run`. To share it, pass `--server.address=0.0.0.0` and set `SENTINEL_DASHBOARD_PASSWORD`. See [security](/sentinel-data-observability/docs/security/).

## sentinel copy-store

Copy a Sentinel store, for example a DuckDB file, into an empty one. It checks the audit chain afterwards. See the [Postgres guide](/sentinel-data-observability/docs/guides/postgres-store/).

```bash
sentinel copy-store --from data/sentinel.duckdb
```

| Option | Meaning | Default |
|---|---|---|
| `--from` | The store to copy, for example `data/sentinel.duckdb` (required) | — |
| `--to` | The empty store | `SENTINEL_DB_URL` |

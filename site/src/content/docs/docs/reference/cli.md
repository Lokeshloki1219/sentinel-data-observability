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
| `--window` | `wiki_rc`: window length in seconds; the contract's row limits scale with it | `60` |
| `--minutes` | `wiki_rc`: stop after this many minutes | run until stopped |
| `--llm` | Add an LLM report per new incident (costs a call each) | off |
| `--fault` | Inject a labelled test fault: `TYPE:COLUMN`, or `TYPE:COLUMN@STAGE` for a bug in a stage. Only the second stage takes `@` (`nyc311_typed` or `wiki_typed`). Test runs never mark a day as done. | none |
| `--report` | Print alerts per run and check, and write a CSV | off |

## sentinel observe-dbt

Observe one dbt build. Run it after `dbt build`, and pass `--dbt-exit $?` (`$LASTEXITCODE` in PowerShell). See the [dbt guide](/sentinel-data-observability/docs/guides/dbt/).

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

Open the dashboard. It needs the `dashboard` extra: `pip install "sentinel-observability[dashboard]"`.

```bash
sentinel dashboard
```

The dashboard listens on this computer only. Any options you add go to `streamlit run`. To share it, pass `--server.address=0.0.0.0` and set `SENTINEL_DASHBOARD_PASSWORD`. See [security](/sentinel-data-observability/docs/security/).

## sentinel web

Run the web app: sign-in, incidents, approvals and the audit log in a browser. It needs `pip install 'sentinel-observability[web]'`. Run one process with one worker; do not start several against one store.

```bash
sentinel web
```

With no accounts it prints a private link, `Open http://127.0.0.1:8600/?key=...`, and opens it in your browser when the host is this computer. Anyone with the link can use the app, so treat it like a password. Add an account and the link stops working for good; the app then asks everyone to sign in.

| Option | Meaning | Default |
|---|---|---|
| `--host` | Address to listen on. Anything other than `127.0.0.1`, `::1` or `localhost` is a network address and needs `--cert` and `--key`, an `https://` `--public-url`, or `--insecure`. | `127.0.0.1` |
| `--port` | Port to listen on | `8600` |
| `--name` | The name recorded on decisions made through the private link | asked in the app |
| `--public-url` | The address people use when a proxy sits in front, for example `https://sentinel.example.com`. Its host is allowed, and `https://` makes cookies secure. | none |
| `--allowed-host` | Another host name the app answers to. Repeat it for several. | none |
| `--cert`, `--key` | A TLS certificate and its key, to serve HTTPS directly (give both) | none |
| `--insecure` | Serve plain HTTP on a network address anyway | off |
| `--no-accounts` | Go back to the private link after every account was removed. It refuses while any account exists. | off |

Accounts are kept in `web-users.sqlite` in Sentinel's data folder (`$SENTINEL_HOME/data`), whatever store you use. Manage them with these subcommands. Names use 1-64 characters from `a-z`, `0-9`, `.`, `_` and `-`; passwords have at least 12.

| Subcommand | What it does |
|---|---|
| `sentinel web add-user NAME` | Add an account. Asks for the password twice; `--password-stdin` reads it from standard input instead. |
| `sentinel web remove-user NAME` | Remove an account and end its sessions. |
| `sentinel web reset-password NAME` | Set a new password and end the account's sessions. `--password-stdin` works here too. |
| `sentinel web list-users` | List the accounts. |
| `sentinel web new-key` | Make a new private-link key; the old link and its sessions stop working. It prints `/?key=...`; add that to your server's address. It refuses when accounts are on. |

Each account change is written to the audit log. If the store is busy, the command says so and the entry waits until the next time.

## sentinel copy-store

Copy a Sentinel store, for example a DuckDB file, into an empty one. It checks the audit chain afterwards. See the [Postgres guide](/sentinel-data-observability/docs/guides/postgres-store/).

```bash
sentinel copy-store --from data/sentinel.duckdb
```

| Option | Meaning | Default |
|---|---|---|
| `--from` | The store to copy, for example `data/sentinel.duckdb` (required) | — |
| `--to` | The empty store | `SENTINEL_DB_URL` |

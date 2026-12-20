---
title: Try it on your pipeline
description: Put Sentinel on one real dataset for a week, then tell us what it caught and what got in the way.
---

v0.1 has run on public samples and on test pipelines. It has not run on anyone else's pipeline yet. This page is a one-week trial on one dataset, and the report we would like back.

## 1. Install

Sentinel needs Python 3.11 or newer.

```bash
pip install "sentinel-observability[all]"
```

Add the extra for your warehouse if you use dbt on one: `[postgres]`, `[snowflake]` or `[bigquery]`. Snowflake and BigQuery have only been tested against fake drivers, so a report from a real account helps the most.

## 2. Pick one dataset

Choose one table that runs once a day or more often, and that someone looks at when it breaks. One dataset is enough.

## 3. Write its contract

Put a contract in `contracts/<dataset>.yaml`, in the folder Sentinel runs from. Start small: the columns that must not be empty and the values that must stay in range.

```yaml
dataset: orders
owner: data-team
criticality: high
accepted_null_pct: {customer_id: 0.01}
expected_ranges: {amount: {min: 0, max: 100000}}
```

[Contract fields](/sentinel-data-observability/docs/reference/contract-fields/) lists every key.

## 4. Call Sentinel after each run

Use the guide that fits your pipeline:

- [dbt](/sentinel-data-observability/docs/guides/dbt/): `sentinel observe-dbt` after each build.
- [Airflow](/sentinel-data-observability/docs/guides/airflow/): a task at the end of the DAG.
- [Plain Python](/sentinel-data-observability/docs/guides/plain-python/): `observe_run` at the end of the script.

Contract rules check the first run. Drift checks start after 5 earlier runs: 5 days for a daily dataset. Until there are 10 earlier runs, a shift in a column's median alerts only when it shows on two runs in a row. With `weekend_baseline_tz` set, weekdays and weekends count apart, so a weekend day waits about 3 weeks.

AI reports are optional. Without a key, incidents are still found, rated and routed by rules, with no written report. See [AI providers](/sentinel-data-observability/docs/guides/ai-providers/) to add one.

## 5. Look at the incidents

Open `sentinel web` (or `sentinel dashboard`) every day or two. For each incident, note whether it was real, and whether the suggested cause was right.

## 6. Tell us how it went

After a week, or as soon as something breaks, [open a trial report](https://github.com/Lokeshloki1219/sentinel-data-observability/issues/new?template=trial-report.yml). It asks for your setup, what Sentinel caught, what it missed, and where you got stuck.

Never paste rows of your data, passwords, keys or warehouse URLs into an issue. Issues are public.

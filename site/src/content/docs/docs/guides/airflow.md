---
title: Airflow
description: Add one last task to an Airflow 3 DAG so Sentinel records every run.
---

Install Sentinel in the Airflow image (under Airflow's constraints file). Add one last task to the DAG that runs whatever happened before it:

```python
from airflow.sdk import get_current_context, task
from sentinel.integrations import airflow as sentinel_airflow

@task(trigger_rule="all_done", retries=3)
def sentinel_check():
    context = get_current_context()
    sentinel_airflow.observe(
        context, "orders",                         # contract
        # end of the data this DAG run covers (a manual run has no interval: its trigger time)
        period_end=context["data_interval_end"] or context["dag_run"].run_after,
        dbt_task_id="dbt_build",                   # optional: the task that ran `dbt build`
        dbt_target="/opt/airflow/dbt/target", warehouse="/opt/airflow/warehouse.duckdb")
```

## What Sentinel records

Every other task of the DAG run becomes a job (failed, `upstream_failed`, retries, duration).

For a failed task, Sentinel also reads why from the task's log: the error, and the last three lines a Bash command printed. It keeps at most 500 characters, hides passwords written in the usual ways, and reads the logs of up to five failed tasks per DAG run. The incident page shows it under Run. The AI report gets this text too, if you use one ([what the AI gets](/sentinel-data-observability/docs/guides/ai-providers/#what-the-ai-gets)). The Airflow user needs access to task logs. Without it, the run is recorded with no reason.

The dbt build is read only if `dbt_task_id` finished in this try of the DAG run. A run whose dbt task never started doesn't report the previous build.

A retried or cleared task makes the next call a new attempt of the same period. Calling it twice on the same state does nothing.

## Connect to Airflow

Set `AIRFLOW_API_URL`, `AIRFLOW_USERNAME` and `AIRFLOW_PASSWORD` for both the task and the web app. Sentinel reads task states through Airflow's REST API.

Approving a re-run in the web app clears a task in that DAG run, so Airflow runs it again. Sentinel picks the task in this order:

1. The earliest failed task.
2. The incident's stage, if it is a task.
3. The dbt task. A dbt model's incident re-runs the dbt task, even when an Airflow task has the model's name.

Each incident links to its DAG run and task in Airflow's UI. Set `AIRFLOW_UI_URL` when the browser reaches Airflow at another address than Sentinel does (in Docker, for example).

## Try it with Docker

A full, runnable example with Docker, dbt and a fault you can approve away is in the repository: [examples/nyc311_airflow_dbt](https://github.com/Lokeshloki1219/sentinel-data-observability/tree/main/examples/nyc311_airflow_dbt). It needs Docker with about 4 GB of memory and runs from that folder:

```bash
docker compose up -d --build     # first build downloads Airflow's image (~1-2 GB)
```

Airflow opens at `http://localhost:8080` and Sentinel's web app at `http://localhost:8600`. The app prints its private link when it starts: `docker compose logs sentinel-web` shows it.

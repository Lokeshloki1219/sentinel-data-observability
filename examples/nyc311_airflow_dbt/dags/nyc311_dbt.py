"""NYC 311 → dbt → Sentinel, one NYC day per DAG run. See ../README.md.

pick_day → wait_for_day → fetch_311_day → dbt_build → sentinel_check

sentinel_check runs whatever happened before it (``trigger_rule="all_done"``) and records the
DAG run, and the dbt build when it ran, as one Sentinel run. Approving a re-run in Sentinel's
dashboard clears the failed task (or dbt_build) in that DAG run, so Airflow runs it again.
"""

from __future__ import annotations

from datetime import date, timedelta

import pendulum
from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG, Param, PokeReturnValue, get_current_context, task

NYC = "America/New_York"
DBT_DIR = "/opt/airflow/dbt"
WAREHOUSE = "/opt/airflow/sentinel/warehouse.duckdb"


def nyc_day(context) -> str:
    """The NYC day a run covers: its ``day`` setting, else the day 3 days before its interval
    ends (by then 311 has published it). A manual run has no interval: its trigger time counts."""
    if context["params"].get("day"):
        return date.fromisoformat(context["params"]["day"]).isoformat()
    end = context.get("data_interval_end") or context["dag_run"].run_after
    last_moment = pendulum.instance(end).in_tz(NYC) - timedelta(seconds=1)
    return (last_moment.date() - timedelta(days=3)).isoformat()


with DAG(
    "nyc311_dbt",
    schedule="@daily",
    # Catch-up runs the last 30 days, one at a time: every run shares the warehouse's tables,
    # so two must never overlap (a backfill's runs don't count toward max_active_runs).
    start_date=pendulum.today(NYC).subtract(days=30),
    catchup=True,
    max_active_runs=1,
    params={
        "day": Param(None, type=["null", "string"], format="date",
                     description="Run this NYC day (YYYY-MM-DD) instead of the scheduled one"),
        "demo_fault": Param(False, type="boolean",
                            description="Blank the borough column on dbt_build's first try only"),
    },
    tags=["sentinel"],
) as dag:

    @task
    def pick_day() -> str:
        return nyc_day(get_current_context())

    @task.sensor(mode="reschedule", poke_interval=30 * 60, timeout=3 * 24 * 3600)
    def wait_for_day(day: str) -> PokeReturnValue:
        """Wait until 311 has published the whole day (it arrives in chunks)."""
        from sentinel.pipeline.real_sources import daily_counts, is_complete
        d = date.fromisoformat(day)
        return PokeReturnValue(is_done=is_complete(d, daily_counts(d - timedelta(days=14), d + timedelta(days=2))))

    @task
    def fetch_311_day(day: str) -> int:
        """Load the day's requests, as published (all text), into raw.requests in the warehouse.
        The table keeps every day: a re-run of an older day's dbt_build reads that day's rows."""
        import json

        import duckdb
        import pandas as pd

        from sentinel.pipeline.real_sources import NYC311_CACHE, NYC311_COLS, fetch_day

        d = date.fromisoformat(day)
        fetch_day(d)  # fetched once, then read from Sentinel's cache
        rows = json.loads((NYC311_CACHE / f"{d.isoformat()}.json").read_text(encoding="utf-8"))
        raw = pd.DataFrame(rows, columns=list(NYC311_COLS)).astype("string")
        with duckdb.connect(WAREHOUSE) as con:
            con.execute("CREATE SCHEMA IF NOT EXISTS raw")
            con.register("day_rows", raw)
            con.execute("CREATE TABLE IF NOT EXISTS raw.requests AS SELECT * FROM day_rows WHERE false")
            con.execute("BEGIN")  # replace the day's rows in one step
            con.execute("DELETE FROM raw.requests WHERE cast(created_date AS date) = ?", [d])
            con.execute("INSERT INTO raw.requests BY NAME SELECT * FROM day_rows")
            con.execute("COMMIT")
        return len(raw)

    dbt_build = BashOperator(
        task_id="dbt_build",
        cwd=DBT_DIR,
        bash_command=(
            "/opt/airflow/dbt-venv/bin/dbt build --profiles-dir . --vars "
            "'{\"day\": \"{{ ti.xcom_pull(task_ids=\"pick_day\") }}\", "
            "\"demo_fault\": {{ (params.demo_fault and ti.try_number == 1) | tojson }}}'"
        ),
        env={"NYC311_WAREHOUSE": WAREHOUSE},
        append_env=True,
    )

    @task(trigger_rule="all_done", retries=3, retry_delay=timedelta(minutes=5))
    def sentinel_check() -> int:
        """Record this DAG run in Sentinel; returns how many incidents it opened. It works out the
        day itself, not from pick_day, so the run is recorded even if pick_day failed."""
        from sentinel.integrations import airflow as sentinel_airflow
        from sentinel.pipeline.real_sources import day_end_utc

        context = get_current_context()
        incidents = sentinel_airflow.observe(
            context, "nyc311_dbt", period_end=day_end_utc(date.fromisoformat(nyc_day(context))),
            dbt_task_id="dbt_build", dbt_target=f"{DBT_DIR}/target", warehouse=WAREHOUSE)
        for inc in incidents:
            print(f"Sentinel incident {inc.incident_id} on {inc.stage}: {[a.metric for a in inc.anomalies]}")
        return len(incidents)

    day = pick_day()
    wait_for_day(day) >> fetch_311_day(day) >> dbt_build >> sentinel_check()

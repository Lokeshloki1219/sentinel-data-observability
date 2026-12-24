// The integration code, as the guides give it (plain-python.md, dbt.md, airflow.md), trimmed to the call.
// Used by the tabs on Get started and by the Integrations page.
const base = import.meta.env.BASE_URL.replace(/\/?$/, "/");

// The smallest contract worth writing: concepts/contracts.md.
export const contract = `dataset: orders
owner: data-team
criticality: high
accepted_null_pct: {customer_id: 0.01}
expected_ranges: {amount: {min: 0, max: 100000}}`;

export const integrations = [
  {
    id: "python",
    name: "Python",
    heading: "Plain Python",
    file: "At the end of your run",
    command: `from sentinel import SentinelStore, observe_run

incidents = observe_run(
    SentinelStore("data/sentinel.duckdb"), "orders",
    period_end=run_end,            # end of the data this run covers
    stages={"orders": orders_df},  # each stage's output, in order
    signals=job_signals,           # duration, retries, exit code
    checks=my_test_results,        # your own tests, e.g. dbt
)`,
    note: "Then open the web app to approve or reject what it suggests.",
    link: { href: `${base}docs/guides/plain-python/`, text: "The Python guide", after: " has the full example." },
    copy: "Copy code",
  },
  {
    id: "dbt",
    name: "dbt",
    heading: "After dbt build",
    file: "Shell, after dbt build",
    command: `dbt build --vars '{day: "2026-12-10"}'
sentinel observe-dbt --contract orders \\
  --warehouse warehouse.duckdb --day 2026-12-10 --dbt-exit $?`,
    note: "Every model becomes a job, every test a check, and the built tables are read read-only. DuckDB, Postgres, Snowflake and BigQuery.",
    link: { href: `${base}docs/guides/dbt/`, text: "The dbt guide", after: " covers each warehouse." },
    copy: "Copy commands",
  },
  {
    id: "airflow",
    name: "Airflow",
    heading: "As the last task of an Airflow 3 DAG",
    file: "Your DAG file",
    command: `from airflow.sdk import get_current_context, task
from sentinel.integrations import airflow as sentinel_airflow

@task(trigger_rule="all_done", retries=3)
def sentinel_check():
    context = get_current_context()
    sentinel_airflow.observe(
        context, "orders",
        period_end=context["data_interval_end"]
        or context["dag_run"].run_after,
        dbt_task_id="dbt_build",  # optional: the dbt build task
    )`,
    note: "As the last task with all_done, it records every run, failed ones too.",
    link: { href: `${base}docs/guides/airflow/`, text: "The Airflow guide", after: " explains each argument." },
    copy: "Copy code",
  },
];

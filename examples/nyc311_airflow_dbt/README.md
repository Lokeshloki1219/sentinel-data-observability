# NYC 311 → dbt → Sentinel on Airflow 3.4

A daily Airflow DAG fetches one day of NYC 311 service requests, builds two dbt models from
it, and lets Sentinel watch each DAG run. Everything runs in Docker: Airflow 3.4
(LocalExecutor, Postgres), dbt-duckdb, and Sentinel's web app.

```
pick_day → wait_for_day → fetch_311_day → dbt_build → sentinel_check
```

- **pick_day**: the NYC day three days before the run's interval ends (311 publishes a day in
  chunks; by then it is complete).
- **wait_for_day**: a sensor that waits until the whole day is published.
- **fetch_311_day**: loads the day, as published, into `raw.requests` in the dbt warehouse.
- **dbt_build**: `dbt build` of `stg_requests` and `requests_by_borough`, with their tests.
- **sentinel_check**: runs last whatever happened before it. It records the DAG run as one
  Sentinel run: every task as a job, the dbt models' tables as data, the dbt tests as checks.

## Run it

Needs Docker with about 4 GB of memory. From this folder:

```bash
docker compose up -d --build     # first build downloads Airflow's image (~1-2 GB)
```

Sentinel keeps its results in a `sentinel` database in the example's Postgres; `airflow-init`
creates it.

**Upgrading from an older copy of this example** (which kept Sentinel's results in a DuckDB file):
bring that history over before anything else starts, or the scheduler records a new run first
and the copy refuses a store that isn't empty:

```bash
docker compose build
docker compose up airflow-init   # starts Postgres, creates the sentinel database, exits
docker compose run --rm --no-deps --entrypoint sentinel airflow-scheduler copy-store --from /opt/airflow/sentinel/data/sentinel.duckdb
docker compose up -d
```

The copy prints the rows per table and whether the audit chain is intact. The file stays where
it was; delete it once you're happy.

- Airflow: http://localhost:8080 (user `airflow`, password `airflow`)
- Sentinel's web app: http://localhost:8600, opened with its private link (next section)

**If you ran a copy that served the old dashboard on port 8501**, start with
`docker compose up -d --build --remove-orphans` once, so its container goes away.

### Open the web app

The app prints a private link each time it starts. Show the newest one and open it:

```bash
docker compose logs sentinel-web | grep Open     # PowerShell: ... | Select-String Open
```

It looks like `http://localhost:8600/?key=...`. Anyone with it can approve actions, so treat it like
a password. A restart makes a new link. The app asks for your name before your first decision.

To sign in with a name and password instead, add an account. The link then stops working for good:

```bash
docker compose exec sentinel-web sentinel web add-user ana     # asks for a password, 12 characters or more
```

Unpause the DAG. It catches up on the last 30 days, one run at a time, so Sentinel learns each
model's normal volume and mix (it compares weekdays with weekdays and weekends with weekends),
then runs daily:

```bash
docker compose exec airflow-scheduler airflow dags unpause nyc311_dbt
```

If it says "No paused DAGs were found", Airflow hasn't read the DAG yet: wait a minute and run it again.

Runs never overlap (`max_active_runs=1`): they share the warehouse's tables. For the same
reason, don't use `airflow backfill create` here: a backfill's runs don't count toward that
limit and would run beside the daily one.

Each run fetches one day from NYC Open Data. A free app token
([data.cityofnewyork.us](https://data.cityofnewyork.us/profile/edit/developer_settings)) in
`SOCRATA_APP_TOKEN` makes throttling less likely: put it in a `.env` file next to
`docker-compose.yaml`.

## Break it, approve the fix, watch it heal

1. **Run a past day again, with the demo fault.** Pick a day from the catch-up a few days
   back, then in Airflow *Trigger DAG* with `day` set to it and `demo_fault` on, or:
   `docker compose exec airflow-scheduler airflow dags trigger nyc311_dbt --conf '{"day": "2026-12-05", "demo_fault": true}'`.
   On its first try `dbt_build` blanks the `borough` column. dbt's own tests still pass (an
   accepted-values test ignores nulls), so Airflow shows the run green.
2. **Sentinel opens an incident** on `stg_requests`: `borough` is null in every row against a
   contract that allows 2%, and `requests_by_borough` collapses to one row. The incident shows
   the run's Airflow tasks and dbt tests, with buttons that open the DAG run and `dbt_build` in
   Airflow. The web app can stay open the whole time.
3. **Approve the re-run** in the web app: open the incident, and under *Decision* pick
   *Rerun stg_requests* as the fix (with an LLM key, the report suggests it), check the preview,
   then press the *Rerun stg_requests* button. Sentinel clears `dbt_build` in that DAG run, and with it
   `sentinel_check`. Airflow runs them again; on its second try `dbt_build` builds the column
   normally, and Sentinel records it as the day's next attempt.
4. **Watch it heal.** The incident closes after three clean runs: the re-run, then two runs of
   later days. Those come with the next two daily runs, or now: trigger the two days after it
   again, each with only `day` set.

A run that fails outright works the same way: if `fetch_311_day` fails, `dbt_build` doesn't
run and Sentinel doesn't read the old dbt results; approving the re-run clears
`fetch_311_day` and everything after it.

## Files

| File | What it is |
|---|---|
| `dags/nyc311_dbt.py` | the DAG |
| `dbt/` | the dbt project (DuckDB warehouse in Sentinel's volume) |
| `contracts/nyc311_dbt.yaml` | Sentinel's contract for the two models, with time limits for the two Airflow jobs |
| `Dockerfile` | Airflow 3.4 + Sentinel (under Airflow's version pins) + dbt in its own venv |
| `docker-compose.yaml` | Airflow (LocalExecutor) + Postgres + Sentinel's web app |

Sentinel's results live in Postgres (the `postgres-db-volume` volume); the dbt warehouse, the
311 cache and incident memory live in the `sentinel-home` volume. `docker compose down -v`
deletes them with the rest. For your own DAG on another warehouse, pass `warehouse=` a
`postgresql://`, `snowflake://` or `bigquery://` URL instead of the DuckDB file (see the
[dbt guide](https://lokeshloki1219.github.io/sentinel-data-observability/docs/guides/dbt/)).

## Limits

- Sentinel's writes take turns: one run's results are saved at a time, across all DAGs. A
  run holds that turn while it writes its report, so a slow LLM call delays the next run's
  save by that long, and any decision made in the web app meanwhile.
- For the sensor, Airflow's API reports only the last poke's duration, so a time limit on
  `wait_for_day` wouldn't measure the whole wait. It has none.
- Clearing a task raises its try number, so a task Sentinel re-ran counts one retry.
- Runs go one at a time (`max_active_runs=1`), so a day 311 publishes late holds up the days
  after it: `wait_for_day` checks every 30 minutes for up to 3 days, then fails and the next
  day starts.

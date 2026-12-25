---
title: Limitations
description: What Sentinel does not do yet.
---

- **Evaluation is synthetic.** The evaluation numbers come from a synthetic PaySim-style generator and injected faults. The real-data runs report alert rates whose alerts were not judged by a person.
- **Small evaluation.** There are 11 labelled fault scenarios. The confidence intervals are wide, and the report-quality rubric is a keyword heuristic, not human grading.
- **One writer at a time.** With the default DuckDB file, one process writes Sentinel's results at a time. The web app waits a few seconds for a writer and `observe` up to a minute, which is fine for one pipeline. On Postgres many processes write at once, but their saves still take turns, one run at a time across all datasets. A run holds its turn while it writes its LLM report, so a decision in the web app can wait that long.
- **dbt reads whole tables.** Each built model's table is read whole into pandas, on every warehouse. An incremental model's table holds its whole history, so each build reads all of it, and on BigQuery that is billed every build. The caps (`SENTINEL_DBT_MAX_ROWS`, `SENTINEL_BIGQUERY_MAX_BYTES`) skip a model that is too big instead of failing the run. Computing the numbers inside the warehouse would remove this limit.
- **No changes in your warehouse.** Quarantine moves rows only in Sentinel's own store, so it needs `keep_rows=True`. Sentinel never deletes or moves rows in a dbt warehouse.
- **Two executable actions.** `quarantine_batch` and `rerun_job` (the demo pipeline's re-run, or clearing a task in an Airflow DAG run). `backfill` is defined but blocked until it has an executor. `observe_run` keeps no copy of your rows unless you pass `keep_rows=True`, so there is nothing to quarantine. Runs from anywhere but the demo and Airflow say why a re-run isn't offered.
- **Airflow.** A re-run counts one retry on the cleared task, because clearing raises its try number. For a reschedule sensor, Airflow's API reports only the last poke's duration, so give sensors no time limit in `job_limits`.
- **Only what the contract states is checked.** Client rules catch meaning-level faults (8 of 10 under realistic noise in the silent-faults probe), but someone has to write them. A small loss of rows or near-duplicates inside normal volume noise still pass.
- **Missing runs.** Sentinel knows when a run was recorded, not which scheduled time it was for. When a run ends after the next one is due, it counts for that one too, so a gap right after it can pass. If one run in the middle is skipped and nobody looks before the next run, no alert is raised.
- **Freshness needs a timestamp.** If a batch carries no event time, freshness is reported as unknown and that check is skipped.
- **Root-cause labels are the weak spot.** On the labelled faults, Claude named the right cause for 27 of 33 reports. Memory of past incidents does not help yet, and should be treated as unproven.
- **Weekend baselines.** A weekend day needs 5 earlier weekend days (about 3 weeks of runs) before its statistical checks run. Public holidays count as weekdays.
- **Snowflake and BigQuery** are tested on one live account each. On Snowflake, name columns in the contract in capitals, as Snowflake reports them.

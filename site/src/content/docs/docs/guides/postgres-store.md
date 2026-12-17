---
title: Postgres store
description: Keep Sentinel's results in Postgres when several processes or machines write.
---

By default Sentinel keeps its results (runs, metrics, incidents, the audit log, contracts) in one DuckDB file, which one process writes at a time. For several pipelines, Airflow workers on several machines, or a dashboard beside busy writers, keep them in Postgres instead:

```bash
pip install "sentinel-observability[postgres] @ git+https://github.com/Lokeshloki1219/sentinel-data-observability"
export SENTINEL_DB_URL=postgresql://user:password@host/sentinel   # an empty database
sentinel copy-store --from data/sentinel.duckdb                   # optional: bring your history over
```

SQLAlchemy's form, `postgresql+psycopg://…` (as in Airflow's own settings), works too. Any other `scheme://` address is refused.

`copy-store` copies into an empty store only, and checks the audit chain afterwards.

## What changes on Postgres

- **Writes.** Several processes and machines write at once. Sentinel's saves still take turns: one run is saved at a time, and it holds that turn while it writes its LLM report and posts to Slack. Viewing the dashboard doesn't wait for a run. A decision there (approve, snooze, dismiss) is a save too, so during a long report it waits for the run, and that dashboard's other page loads wait behind it.
- **Memory.** Incident memory stays in local files (`chroma_data/` in the home folder), so each machine has its own. A worker on another machine doesn't see the memories this one writes. Chroma, which keeps them, supports one writing process per folder. The dashboard and the runs both write to it (on a decision, and when an incident closes itself), so two processes writing at once can lose a memory. A failed memory write is logged and the decision or run still goes through.
- **Quarantine.** Sentinel keeps no copy of your rows, so quarantine isn't offered. `keep_rows=True` is refused, and the PaySim demo runs without it. Copied runs lose it too: their rows stay in the file.

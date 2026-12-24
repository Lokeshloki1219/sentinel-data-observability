---
title: Plain Python
description: Write a contract, call observe_run at the end of a pipeline run, and read the incidents.
---

Write one data contract per dataset. Sentinel checks only what the contract declares, plus statistical drift once a dataset has history.

```yaml
# contracts/orders.yaml  (Sentinel looks in contracts/ in the folder it runs from)
dataset: orders
owner: data-team
criticality: high
accepted_null_pct: {customer_id: 0.01}
expected_ranges: {amount: {min: 0, max: 100000}}
```

At the end of each pipeline run, tell Sentinel what the run produced:

```python
from datetime import datetime, timezone

import pandas as pd

from sentinel import ExternalCheck, JobStatus, OperationalSignals, SentinelStore, observe_run

store = SentinelStore("data/sentinel.duckdb")  # Sentinel's own results
orders = pd.DataFrame({"order_id": [1, 2, 3], "customer_id": [10, None, 12], "amount": [9.5, 20.0, -1.0]})

incidents = observe_run(
    store, "orders",  # contracts/orders.yaml
    period_end=datetime(2026, 12, 10, tzinfo=timezone.utc),  # end of the data this run covers
    stages={"orders": orders},  # each stage's output, in pipeline order
    signals=[OperationalSignals(job_name="load_orders", status=JobStatus.success,
                                started_at=datetime(2026, 12, 10, 6, tzinfo=timezone.utc), duration_seconds=42.0)],
    checks=[ExternalCheck(name="orders_unique", status="pass")],  # your own tests, e.g. dbt
    delivery_id="2026-12-10#1",  # a repeat of the same delivery is ignored
    code_version="3f9c2ab",  # shown to the LLM report
)
for incident in incidents:
    print(incident.stage, [a.metric for a in incident.anomalies])
```

Then open `sentinel web` to see the incidents and approve or reject the suggested actions.

`observe_run` keeps no copy of your rows unless you pass `keep_rows=True`, which quarantine needs.

When a job fails, pass its error text as `OperationalSignals(..., status=JobStatus.failed, error_message=str(error))`. The AI report then works from the real reason. The text goes to [your AI provider](/sentinel-data-observability/docs/guides/ai-providers/#what-the-ai-gets).

## The pipeline map

To draw your pipeline, the web app needs to know which job feeds which. Name them in `upstream_jobs`, and give a job the name of the stage it builds:

```python
signals = [
    OperationalSignals(job_name="raw_orders", status=JobStatus.success, started_at=start),
    OperationalSignals(job_name="cleaned_orders", status=JobStatus.success, started_at=start, upstream_jobs=["raw_orders"]),
]
```

Without `upstream_jobs`, the app lists the steps and draws no links.

## Slack alerts

Set `SLACK_WEBHOOK_URL` in the environment or `.env`, and `observe_run` posts every new high or critical incident to that channel. Pass `slack_webhook=""` to keep one call quiet.

## Your own checks

Results of your own checks go in as `observe_run(..., checks=[ExternalCheck(name=..., status="fail")])`. A check alert clears once later runs report `pass` for it. `not_run` neither alerts nor clears.

## Job limits

Every job is checked against that job's own history in the same dataset. Duration and retry limits apply to data stages and to the jobs named in the contract's `job_limits`. A long-waiting sensor is therefore not a timeout.

```yaml
job_limits:
  fetch_311_day: {max_duration_seconds: 600, max_retries: 3}
```

See [contract fields](/sentinel-data-observability/docs/reference/contract-fields/) for every key.

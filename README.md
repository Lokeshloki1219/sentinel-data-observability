# Sentinel

[![tests](https://github.com/Lokeshloki1219/sentinel-data-observability/actions/workflows/tests.yml/badge.svg)](https://github.com/Lokeshloki1219/sentinel-data-observability/actions/workflows/tests.yml)
[![PyPI](https://img.shields.io/pypi/v/sentinel-observability.svg)](https://pypi.org/project/sentinel-observability/)
[![python: 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://pypi.org/project/sentinel-observability/)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/Lokeshloki1219/sentinel-data-observability/blob/main/LICENSE)

**Open-source data observability for batch pipelines, with a person approving every fix.**

A pipeline can finish without an error and still deliver wrong data. Sentinel checks the data each run
produces, along with the jobs that produced it. When something looks wrong, it groups the symptoms into
one incident, suggests the likely cause and proposes a fix. Nothing changes until someone approves it.

![The Sentinel web app on sample data: customer_id is empty in every row of cleaned_orders. It shows the likely cause, the decision to quarantine the rows or answer another way, and a chart of the null rate jumping from 0% to 100%.](https://raw.githubusercontent.com/Lokeshloki1219/sentinel-data-observability/main/site/src/assets/app/incident-light.webp)

**[Documentation](https://lokeshloki1219.github.io/sentinel-data-observability/docs/)** · [Changelog](https://lokeshloki1219.github.io/sentinel-data-observability/docs/changelog/) · [Limitations](https://lokeshloki1219.github.io/sentinel-data-observability/docs/limitations/) · [Issues](https://github.com/Lokeshloki1219/sentinel-data-observability/issues)

## Features

- **Data checks:** freshness, row counts, nulls, schema changes, shifted values, invalid values and
  duplicates.
- **Job checks:** failures, skips, timeouts, out-of-memory kills, slow runs and repeated retries.
- **Your rules and your history:** each dataset has a short YAML contract, and each run is also compared
  with the runs before it.
- **Root-cause reports (optional):** an AI model explains the incident and suggests a fix. The checks,
  incidents and approvals all work without one.
- **Approved fixes only:** quarantine a bad batch, which you can undo, or re-run a job. Each decision goes
  into a tamper-evident audit log.
- **Fits your stack:** plain Python, dbt and Airflow, with alerts in Slack.

[See everything Sentinel detects](https://lokeshloki1219.github.io/sentinel-data-observability/docs/concepts/what-it-detects/).

## Quick start

You need Python 3.11 or newer and internet access. No API key is required.

```bash
pip install "sentinel-observability[all]"
sentinel try nyc311 --from 2026-11-01 --to 2026-11-14
sentinel web
```

`sentinel try` checks two weeks of real New York City service requests, one run per day, and prints a line
for each day. In our run it opened one incident, on 13 November, when the mix of complaint types shifted.
`sentinel web` opens the web app in your browser, where you can look into it.

Sentinel keeps its results in a `data/` folder where you run it. The `all` extra adds the web app, incident
memory, Claude and Postgres; `pip install sentinel-observability` installs the core without them.

## Use Sentinel in your own pipeline

**1. Write a contract.** Save it in a `contracts/` folder where your pipeline runs:

```yaml
# contracts/orders.yaml
dataset: orders
owner: data-team
criticality: high
accepted_null_pct: {customer_id: 0.01}
expected_ranges: {amount: {min: 0, max: 100000}}
```

**2. Report each run.** Call `observe_run` at the end of the pipeline:

```python
from datetime import datetime, timezone

import pandas as pd

from sentinel import JobStatus, OperationalSignals, SentinelStore, observe_run

store = SentinelStore("data/sentinel.duckdb")  # Sentinel's own results
orders = pd.DataFrame({"order_id": [1, 2, 3], "customer_id": [10, None, 12], "amount": [9.5, 20.0, -1.0]})

incidents = observe_run(
    store, "orders",                                         # contracts/orders.yaml
    period_end=datetime(2026, 12, 10, tzinfo=timezone.utc),  # end of the data this run covers
    stages={"orders": orders},                               # each step's output, in order
    signals=[OperationalSignals(job_name="load_orders", status=JobStatus.success,
                                started_at=datetime(2026, 12, 10, 6, tzinfo=timezone.utc), duration_seconds=42.0)],
)
for incident in incidents:
    print(incident.stage, [a.metric for a in incident.anomalies])
```

The empty `customer_id` and the negative `amount` break the contract, so this example opens an incident
on `orders`.

**3. Review it.** Run `sentinel web` in the same folder, look at the incident and choose what to do.

Contract limits apply from the first run. Comparisons with past runs start once a dataset has five of them.
Sentinel doesn't store your rows unless you pass `keep_rows=True`, which quarantine needs.

## Integrations

| Tool | How to connect it |
|---|---|
| Python | Call `observe_run` after each run ([guide](https://lokeshloki1219.github.io/sentinel-data-observability/docs/guides/plain-python/)) |
| dbt | Run `sentinel observe-dbt` after `dbt build`, on DuckDB, Postgres, Snowflake or BigQuery ([guide](https://lokeshloki1219.github.io/sentinel-data-observability/docs/guides/dbt/)) |
| Airflow 3 | Add one task to the end of your DAG ([guide](https://lokeshloki1219.github.io/sentinel-data-observability/docs/guides/airflow/), [Docker example](https://github.com/Lokeshloki1219/sentinel-data-observability/tree/main/examples/nyc311_airflow_dbt)) |
| Slack | Set `SLACK_WEBHOOK_URL` to get high and critical incidents ([settings](https://lokeshloki1219.github.io/sentinel-data-observability/docs/reference/settings/)) |
| Postgres | Keep Sentinel's results there when several machines write ([guide](https://lokeshloki1219.github.io/sentinel-data-observability/docs/guides/postgres-store/)) |

The web app runs on your own computer by default. To share it with a team, add an account for each person
and serve it over HTTPS ([guide](https://lokeshloki1219.github.io/sentinel-data-observability/docs/guides/web-app/)).

## AI reports

Reports are off until you ask for them. Put a key in a `.env` file where you run Sentinel:

```bash
SENTINEL_LLM_API_KEY=your-key   # Claude is the default provider
```

Then pass a reporter to `observe_run`, or add `--llm` to `sentinel try` and `sentinel observe-dbt`:

```python
from sentinel.reasoning.reporter import make_reporter

observe_run(..., reporter=make_reporter())
```

Each new incident usually costs one AI call. You can also use Gemini, OpenAI, Azure, Groq, OpenRouter, Ollama
or vLLM. The model receives summaries, not your tables' rows, though a summary can include a few single
values. The [AI guide](https://lokeshloki1219.github.io/sentinel-data-observability/docs/guides/ai-providers/) covers setup and lists exactly what is sent.

## How it works

![The operating loop: observe, reason, propose, approve, act, remember, then watch the next runs](https://raw.githubusercontent.com/Lokeshloki1219/sentinel-data-observability/main/docs/operating-loop.gif)

Every run goes through this loop once and stops for a person before anything changes. After a fix, Sentinel
watches the next runs and closes the incident once they are clean.

For more, watch [one incident from start to finish](https://github.com/Lokeshloki1219/sentinel-data-observability/blob/main/docs/demo.mp4), or read the
[architecture](https://github.com/Lokeshloki1219/sentinel-data-observability/blob/main/docs/architecture.md) and the [design write-up](https://github.com/Lokeshloki1219/sentinel-data-observability/blob/main/docs/writeup.md).

## Evaluation

| Test | Result |
|---|---|
| 11 obvious faults injected into synthetic data | All detected, no false positives |
| The same data with smaller and smaller faults | Detected 67% of row-count, 83% of null and 71% of shifted-value faults |
| 10 quiet faults, such as swapped columns or lost labels | 10 detected with steady row counts, 8 when they vary by 20% a day |
| Real NYC data around Hurricane Ida (2021) | Both days of the storm flagged |
| Root cause named by Claude Sonnet 4.6 | Correct in 27 of 33 reports |

These are small tests, mostly on synthetic data. The Claude result is older than the current prompt, and
memory of past incidents has not improved the reports so far. The
[full evaluation](https://github.com/Lokeshloki1219/sentinel-data-observability/blob/main/docs/evaluation.md) covers the method, what was missed and how to run it.

## Limitations

- Sentinel is an early release. It has run on public data and test pipelines, but not yet in another
  team's production.
- It finds what your contract describes and what differs from past runs. A small loss of rows within normal
  variation can pass unnoticed.
- Quarantine works on Sentinel's own copy of the rows and never touches your warehouse. Re-runs work only
  for Airflow and the built-in demo.
- Snowflake and BigQuery have each been tested on one live account.

The [limitations page](https://lokeshloki1219.github.io/sentinel-data-observability/docs/limitations/) has the full list. If you'd like to help, try Sentinel on
[one dataset for a week](https://lokeshloki1219.github.io/sentinel-data-observability/docs/try-on-your-pipeline/) and tell us what it missed.

## Development

You need Python 3.11 or newer and Node 22 or newer.

```bash
git clone https://github.com/Lokeshloki1219/sentinel-data-observability.git
cd sentinel-data-observability
python -m venv .venv
.venv\Scripts\activate            # macOS and Linux: source .venv/bin/activate
pip install -e ".[dev]"
npm --prefix web ci               # build the web app's screens
npm --prefix web run build
python scripts/seed_demo.py --fresh
sentinel web                      # opens with demo incidents
```

Run `pytest -q` and `ruff check .` before you open a pull request.

## License

Sentinel is released under the [MIT License](https://github.com/Lokeshloki1219/sentinel-data-observability/blob/main/LICENSE).

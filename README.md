# Sentinel

[![tests](https://github.com/Lokeshloki1219/sentinel-data-observability/actions/workflows/tests.yml/badge.svg)](https://github.com/Lokeshloki1219/sentinel-data-observability/actions/workflows/tests.yml)
[![PyPI](https://img.shields.io/pypi/v/sentinel-observability.svg)](https://pypi.org/project/sentinel-observability/)
[![python: 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://pypi.org/project/sentinel-observability/)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/Lokeshloki1219/sentinel-data-observability/blob/main/LICENSE)

**Every job in your pipeline passed. Is the data right?**

Sentinel checks the data each pipeline run produces, along with the jobs that produced it. When
something looks wrong, it groups the symptoms into one incident, suggests the likely cause and offers
a fix. Nothing changes until a person approves.

![The Sentinel web app on sample data: customer_id is empty in every row of cleaned_orders. It shows the likely cause, the decision to quarantine the rows or answer another way, and a chart of the null rate jumping from 0% to 100%.](https://raw.githubusercontent.com/Lokeshloki1219/sentinel-data-observability/main/site/src/assets/app/incident-light.webp)

_The web app on sample data: what broke, the likely cause, and your decision._

[Documentation](https://lokeshloki1219.github.io/sentinel-data-observability/docs/) ·
[Changelog](https://lokeshloki1219.github.io/sentinel-data-observability/docs/changelog/) ·
[Limitations](https://lokeshloki1219.github.io/sentinel-data-observability/docs/limitations/) ·
[Report a problem](https://github.com/Lokeshloki1219/sentinel-data-observability/issues)

## What it does

- **Checks the data.** Late data, missing or extra rows, empty values, changed columns, shifted
  values, impossible values and duplicates.
- **Checks the jobs.** Failed, skipped, slow, timed out, out of memory, or retried too often.
- **Uses your rules and your history.** You write a short contract for each dataset. Sentinel also
  compares each run with the runs before it.
- **Suggests a cause.** Turn on written reports and an AI explains each incident. Everything else works
  without one.
- **Asks before it acts.** It can set a bad batch aside or re-run a job, and only when you approve.
  Every decision goes into an audit log that shows if an entry was changed.

It works with plain Python, dbt and Airflow.

## Try it

You need Python 3.11 or newer and internet access. You don't need an API key.

```bash
pip install "sentinel-observability[all]"
sentinel try nyc311 --from 2026-11-01 --to 2026-11-14
sentinel web
```

The second command checks two weeks of real New York City service requests, one run per day. The third
opens the web app in your browser with a private link. Sentinel keeps its results in `data/`, in the
folder you run it from.

## Use Sentinel in your own pipeline

**1. Write a contract.** Sentinel looks for it in `contracts/`, in the folder you run it from:

```yaml
# contracts/orders.yaml
dataset: orders
owner: data-team
criticality: high
accepted_null_pct: {customer_id: 0.01}
expected_ranges: {amount: {min: 0, max: 100000}}
```

**2. Report each run.** Call `observe_run` at the end of your pipeline:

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

This example has an empty `customer_id` and a negative `amount`, so it reports an incident on `orders`.

**3. Decide.** Run `sentinel web` in the same folder to see the incident and answer it.

Your contract's limits apply from the first run. Checks against history start after 5 runs. Sentinel
keeps no copy of your rows unless you pass `keep_rows=True`, which setting a batch aside needs.

| You use | Do this |
|---|---|
| Python | Call `observe_run`: [Python guide](https://lokeshloki1219.github.io/sentinel-data-observability/docs/guides/plain-python/) |
| dbt | Run `sentinel observe-dbt` after `dbt build`: [dbt guide](https://lokeshloki1219.github.io/sentinel-data-observability/docs/guides/dbt/) |
| Airflow 3 | Add one last task to your DAG: [Airflow guide](https://lokeshloki1219.github.io/sentinel-data-observability/docs/guides/airflow/), or the [Docker example](https://github.com/Lokeshloki1219/sentinel-data-observability/tree/main/examples/nyc311_airflow_dbt) |
| Several machines | Keep the results in Postgres: [Postgres guide](https://lokeshloki1219.github.io/sentinel-data-observability/docs/guides/postgres-store/) |
| A team | Give each person an account: [web app guide](https://lokeshloki1219.github.io/sentinel-data-observability/docs/guides/web-app/) |

Not sure yet? [Try it on one dataset for a week](https://lokeshloki1219.github.io/sentinel-data-observability/docs/try-on-your-pipeline/).

## Written reports (optional)

1. Put a key in a `.env` file in the folder you run Sentinel from. Claude is the default:

   ```bash
   SENTINEL_LLM_API_KEY=your-key
   ```

2. Ask for reports. In Python, pass a reporter to `observe_run`:

   ```python
   from sentinel.reasoning.reporter import make_reporter

   observe_run(..., reporter=make_reporter())
   ```

   On the command line, add `--llm` to `sentinel try` or `sentinel observe-dbt`.

Each new incident then usually costs one AI call. Gemini, OpenAI, Azure, Groq, OpenRouter, Ollama and vLLM work
too, with one more install. The AI gets summaries of the data, never your tables' rows, but a few single
values can be in those summaries. The
[AI guide](https://lokeshloki1219.github.io/sentinel-data-observability/docs/guides/ai-providers/) has the
setup for each provider and lists exactly what is sent.

## How it works

![The operating loop: observe, reason, propose, approve, act, remember, then watch the next runs](https://raw.githubusercontent.com/Lokeshloki1219/sentinel-data-observability/main/docs/operating-loop.gif)

Each run goes round this loop once, and it stops at a person before anything changes. After a fix,
Sentinel watches the next runs and closes the incident once they are clean.

[See one incident followed all the way round (video)](https://github.com/Lokeshloki1219/sentinel-data-observability/blob/main/docs/demo.mp4),
or read the [architecture](https://github.com/Lokeshloki1219/sentinel-data-observability/blob/main/docs/architecture.md)
and the [design write-up](https://github.com/Lokeshloki1219/sentinel-data-observability/blob/main/docs/writeup.md).

## How well it works

| Tested on | Result |
|---|---|
| 11 obvious faults put into sample data | All found, no false alarms |
| The same kinds of fault, made smaller and smaller | Found 67% of row-count, 83% of empty-value and 71% of shifted-value faults |
| 10 quiet faults, such as two columns swapped or labels lost | 10 found with steady row counts, 8 when they vary by 20% a day |
| Real NYC data around Hurricane Ida, 2021 | Flagged on both days it hit |
| Likely cause named by Claude | Right in 27 of 33 reports |

Read these with care. The faults were made for the test, the set is small, and the Claude result is from
before later changes to what the AI is told. Memory of past incidents has not improved the reports yet.
The [full results](https://github.com/Lokeshloki1219/sentinel-data-observability/blob/main/docs/evaluation.md)
show what it missed and how to run the tests yourself.

## Good to know

- Sentinel checks what your contract says, plus changes from past runs. A small loss of rows inside
  your normal ups and downs still passes.
- Sentinel never deletes or moves rows in your warehouse. Setting a batch aside works on its own copy of
  the rows. Re-runs work for Airflow and the built-in demo.
- Snowflake and BigQuery are tested with stand-ins, not live accounts.

The [limitations page](https://lokeshloki1219.github.io/sentinel-data-observability/docs/limitations/) has the rest.

## Work on Sentinel

You need Python 3.11 or newer and Node 22 or newer.

```bash
git clone https://github.com/Lokeshloki1219/sentinel-data-observability.git
cd sentinel-data-observability
python -m venv .venv
.venv\Scripts\activate            # macOS and Linux: source .venv/bin/activate
pip install -e ".[dev]"
npm --prefix web ci               # the web app's screens
npm --prefix web run build
python scripts/seed_demo.py --fresh
sentinel web                      # the app, with demo incidents
```

Run `pytest -q` and `ruff check .` before you open a pull request.

## License

[MIT](https://github.com/Lokeshloki1219/sentinel-data-observability/blob/main/LICENSE)

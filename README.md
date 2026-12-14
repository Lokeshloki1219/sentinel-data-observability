# Sentinel

[![tests](https://github.com/Lokeshloki1219/sentinel-data-observability/actions/workflows/tests.yml/badge.svg)](https://github.com/Lokeshloki1219/sentinel-data-observability/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![python: 3.11 | 3.12](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue.svg)](pyproject.toml)

**An LLM-powered agentic data-pipeline observability system.**

Sentinel sits alongside a running data pipeline and watches **two signal streams together** —
the **data** produced by each run and the **operational state** of the pipeline jobs. It
detects anomalies with rule-based and statistical checks (z-score, PSI, SLAs) driven by a
declarative per-dataset **intent** file, uses an LLM to **correlate symptoms with
causes** into a structured incident report, and — for a small set of safe, reversible
actions — executes a fix **only after explicit human approval**. Every incident, decision,
and outcome is remembered, so diagnoses improve over time.

> **Not an AI code assistant.** Cursor/Copilot help you *write code in an editor*. Sentinel
> watches *running data* and reacts to *live data problems* — silent data-quality failures
> that pass infrastructure monitoring because the job exits cleanly but the data is wrong.

**Operating loop:** `Observe → Reason → Propose → Approve → Act → Remember`, with continuous
watching of subsequent runs for auto-resolution. See [docs/architecture.md](docs/architecture.md)
and the [design write-up](docs/writeup.md).

## Demo

![Sentinel demo: every job in a run succeeds but raw_transactions gets 4,000 rows instead of about 9,900; Sentinel groups the symptoms into one incident, the LLM traces it to a partial batch from the source, a person approves quarantining it, and the incident closes after three clean runs. It ends with Sentinel flagging Hurricane Ida in real NYC 311 data.](docs/demo.gif)

> _One detection, followed round the loop. Every job in a `transactions` run exits 0, but
> `raw_transactions` gets 4,000 rows where ~9,900 is normal. Sentinel groups the symptoms into one
> incident, the LLM traces it to a partial batch from the source (82% confidence), a person approves
> quarantining the batch, and the incident closes after three clean runs. The detection, numbers
> and diagnosis come from a real run; the approval and the runs after it show what happens next.
> The last scene is real NYC 311 data, where Sentinel flagged Hurricane Ida.
> [Sharper MP4](docs/demo.mp4)._
>
> _Try it with `python scripts/seed_demo.py --fresh` → `sentinel dashboard`; the
> **🔀 Pipeline Flow** tab animates each run live._

## Architecture — six layers

![How Sentinel works: your data, contract and signals, detect, reason, decide and act](docs/architecture.png)

Each run goes round this loop once. The highlight shows where the run is; it stops at a person before anything changes:

![The operating loop: observe, reason, propose, approve, act, remember, then watch the next runs](docs/operating-loop.gif)

| # | Layer | Module | Fidelity |
|---|-------|--------|----------|
| 1 | Intent | `intent/` | Light config — per-dataset SLAs/expectations |
| 2 | Observability | `observability/` | **Full (core)** — two-stream metrics + detection |
| 3 | Reasoning | `reasoning/` | **Full (core)** — LLM root-cause correlation |
| 4 | Action | `action/` | Constrained — 2 reversible, gated actions |
| 5 | Memory | `memory/` | **Full (differentiator)** — RAG over incident history |
| 6 | Governance | `governance/` | Light–medium — risk gate, suppression, audit, auto-resolve |

`sentinel/orchestrator.py` wires these into the full control loop (Spec §10).

## What it detects

Sentinel watches **two signal streams per stage** — the data produced (🟠 *data errors*) and
the job that produced it (🔴 *pipeline errors*) — and **correlates** them.

| Stream | Check | Catches | How |
|---|---|---|---|
| 🟠 Data | **Freshness** | late / stale data | `freshness_minutes` > SLA |
| 🟠 Data | **Volume** | too few / too many rows | rolling z‑score ≥ 3 or outside bounds |
| 🟠 Data | **Null‑rate** | completeness spikes | per‑column threshold or z ≥ 3 |
| 🟠 Data | **Schema** | column added / removed / retyped | schema‑hash diff |
| 🟠 Data | **Distribution** | value drift | PSI ≥ 0.2 / median z ≥ 3 |
| 🟠 Data | **Validity / range** | impossible values (negatives, sensor spikes) | min/max vs configured range |
| 🟠 Data | **Uniqueness** | duplicate rows / non‑idempotent retries | duplicate‑rate on a key |
| 🔴 Ops | **OOM** | out‑of‑memory kill | job failed, exit code 137 |
| 🔴 Ops | **Timeout** | hung / over‑SLA job | exit 124 or duration > SLA |
| 🔴 Ops | **Slow / compute** | compute pressure, skew | duration z‑score spike |
| 🔴 Ops | **Retry storm** | API throttling (429), instability | retries over ceiling |
| 🔴 Ops | **Job failed / skipped** | upstream failure | orchestrator status (`failed`, `skipped`, `upstream_failed`) |
| ⚪ Yours | **External checks** | anything your own tests catch (e.g. dbt tests) | `fail`/`error` → high, `warn` → low |

Operational signals are read from the job's `status / duration / retries / exit_code` — exactly
how a real orchestrator (Prefect / Airflow / Spark) exposes them. Every job is checked, also a
job that produces no table (a fetch, a sensor, a dbt task), against that job's own history in the
same dataset. Duration and retry limits apply to data stages and to the jobs named in the
contract's `job_limits`, so a long-waiting sensor is not a timeout:

```yaml
job_limits:
  fetch_311_day: {max_duration_seconds: 600, max_retries: 3}
```

Results of your own checks go in as `observe_run(..., checks=[ExternalCheck(name=..., status="fail")])`.
A check alert clears once later runs report `pass` for it; `not_run` neither alerts nor clears. (Validity, uniqueness, and the
operational checks **extend** the spec's normative five — additively and opt-in via Intent.)

**The differentiator — correlation:** when an upstream job failure *causes* a downstream data
fault, Sentinel flags both, groups them into one incident (most upstream stage first) and gives
the LLM every symptom plus the jobs' operational signals, so it can name the failing job rather
than the data. How well it *labels* that cause is measured below, and is currently the weak spot.

**Out of scope** (documented, not built): streaming‑runtime failures (backpressure, poison
pills, rebalance storms), orchestration‑*engine* problems (circular DAGs), and subtle in‑range
hardware corruption. Sentinel complements crash‑monitoring tools (Datadog / PagerDuty) — it
catches *silent data* failures and correlates them with job state, rather than re‑alerting
infrastructure crashes.

## Live pipeline-flow animation

The dashboard's **🔀 Pipeline Flow** tab renders the real data architecture as a live animated
canvas: a batch streams through the stages, the broken stage glows, and the two error classes
are colour‑coded with the cross‑signal correlation drawn in. Click **▶ Run a batch** (optionally
injecting any fault) to watch detection happen in‑flight.

```mermaid
flowchart LR
    SRC["PaySim<br/>source"] -->|batch| RAW[raw] --> CLN[cleaned] --> ENR[enriched] --> FRD[fraud_features] --> DW["DuckDB<br/>warehouse"]
    RAW -. data metrics + ops signals .-> DET{{DETECTION}}
    CLN -. taps .-> DET
    ENR -. taps .-> DET
    FRD -. taps .-> DET
    ENR -. "🔴 job failed (OOM/timeout)" .-> DET
    FRD -. "🟠 nulls / volume drop" .-> DET
    ENR == "caused-by ➜" ==> FRD

    classDef ok fill:#16341f,stroke:#22c55e,color:#d1fae5;
    classDef data fill:#3a2a07,stroke:#f59e0b,color:#fde68a;
    classDef ops fill:#3a0f12,stroke:#ef4444,color:#fecaca;
    class SRC,RAW,CLN,DW ok;
    class FRD data;
    class ENR ops;
```

🟢 healthy · 🟠 data error · 🔴 pipeline error · ➜ caused‑by correlation. See
[docs/architecture.md](docs/architecture.md) for the full diagrams.

## Quick start

```bash
# 1. Create the environment and install (Python 3.11 or 3.12)
python -m venv .venv
.venv\Scripts\activate        # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"     # add ",viz" to regenerate the charts

# 2. (optional) configure — only needed for LLM reports / Slack
copy .env.example .env      # macOS/Linux: cp; set ANTHROPIC_API_KEY and/or SLACK_WEBHOOK_URL

# 3. Seed the live dashboard DB (no API key needed)
python scripts/seed_demo.py --fresh

# 4. Launch the dashboard
sentinel dashboard
```

To use Sentinel from your own project, install it from this repository. The core alone runs the
whole loop with rules. The extras add `memory` (similar past incidents), `llm` (Claude reports) and
`dashboard`, or all three (`gemini` and `openai` add the other report providers, see
[Other LLM providers](#other-llm-providers)):

```bash
pip install "sentinel-observability[all] @ git+https://github.com/Lokeshloki1219/sentinel-data-observability"
```

### Use Sentinel in your own pipeline

Write one data contract per dataset. Sentinel checks only what it declares, plus statistical
drift once a dataset has history:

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

Then open `sentinel dashboard` to see the incidents and approve or reject the suggested actions.
`observe_run` keeps no copy of your rows unless you pass `keep_rows=True`, which quarantine needs.

**dbt.** Run `sentinel observe-dbt` right after each build, from the dbt project folder:

```bash
dbt build --vars '{day: "2026-12-10"}'
sentinel observe-dbt --contract orders --warehouse warehouse.duckdb --day 2026-12-10 --dbt-exit $?
```

Every model, seed, snapshot and hook becomes a job (a skipped model counts as `upstream_failed`),
every test a check, and the tables of the models that built are read (read-only) as stages.
`--day` means the end of that day in the contract's `weekend_baseline_tz`, else UTC. Observing
the same build twice does nothing. Pass `--dbt-exit $?`: when dbt can't start (a parse error, exit 2) it
writes no results and leaves the previous build's in `target/`, so Sentinel reads nothing and
records the `dbt` job as failed. It does the same for results whose `invocation_id` is already
recorded for another day. From Python: `sentinel.integrations.dbt.observe_dbt(...)`, which also
takes `not_before` (the build's start time) to refuse older results.

`--warehouse` is where dbt builds: a DuckDB file, or one of these URLs. Give Sentinel a role that
can only read the models. Put a URL with a password in `SENTINEL_WAREHOUSE_URL` (for example in
`.env`) and leave `--warehouse` out: a command line is kept in shell history, shown in the process
list, and printed in Airflow's task log.

| Warehouse | `--warehouse` | Install | Read-only access |
|---|---|---|---|
| DuckDB | `warehouse.duckdb` | (included) | opened read-only |
| Postgres | `postgresql://user:password@host/db` (the database dbt builds into) | `[postgres]` | a role with `SELECT` on the models' schemas; Sentinel's session is read-only too |
| Snowflake | `snowflake://user:password@account/database?warehouse=WH&role=READER` (other query keys go to `snowflake.connector.connect`) | `[snowflake]` | a role with `USAGE` and `SELECT` on the models |
| BigQuery | `bigquery://project?location=EU` (signs in with Google's default credentials) | `[bigquery]` | BigQuery Data Viewer and Job User |

Snowflake and BigQuery are tested against fake drivers, not live accounts: please report what
breaks. Each column is typed from its declared warehouse type, so a column's type doesn't
change with its values, its NULLs or the computer's time zone, which would raise a false schema
alarm. A model over `SENTINEL_DBT_MAX_ROWS` rows (or, on BigQuery, over
`SENTINEL_BIGQUERY_MAX_BYTES` billed) isn't measured: it gets a low `sentinel_model_too_large.<model>`
warning, and the rest of the build is recorded.

*Upgrading:* models observed from a DuckDB warehouse before this version get **one schema alarm**
on their next build, because their columns are now typed consistently (for example `int32` →
`Int64`, `datetime64[us, <your time zone>]` → `datetime64[us, UTC]`). Dismiss that one.

**Airflow 3.** Install Sentinel in the Airflow image (under Airflow's constraints file) and add
one last task to the DAG that runs whatever happened before it:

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

Every other task of the DAG run becomes a job (failed, `upstream_failed`, retries, duration).
The dbt build is read only if `dbt_task_id` finished in this try of the DAG run, so a run whose
dbt task never started doesn't report the previous build. A retried or cleared task makes the
next call a new attempt of the same period; calling it twice on the same state does nothing.

Set `AIRFLOW_API_URL`, `AIRFLOW_USERNAME` and `AIRFLOW_PASSWORD` for both the task and the
dashboard. Sentinel reads task states through Airflow's REST API, and approving a re-run in the
dashboard clears a task in that DAG run so Airflow runs it again: the earliest failed task,
else the incident's stage if it is a task, else the dbt task (a dbt model's incident re-runs the
dbt task, even when an Airflow task has the model's name). Each incident links to its DAG run
and task in Airflow's UI; set `AIRFLOW_UI_URL` when the browser reaches Airflow at another
address than Sentinel does (in Docker, for example). A full, runnable example with
Docker, dbt and a fault you can approve away is in
[examples/nyc311_airflow_dbt](examples/nyc311_airflow_dbt/README.md).

**Developing without spending Claude credit.** Set `SENTINEL_LLM_PROVIDER=gemini` and
`GEMINI_API_KEY` (free key from Google AI Studio), and run `pip install -e ".[gemini]"`. LLM
reports, the dashboard and `run_experiments --use-llm` then use Gemini. Its answers are cached
separately and its results record the model. **Gemini scores are for development only:**
they don't predict Claude's, and every published number in this README is from Claude.
Free-tier quotas are small and per model (`gemini-3.5-flash` allowed only 20 requests a
day), so the default is `gemini-3.5-flash-lite`, and `--samples 1` makes a dev eval about
33 calls instead of 77. Switch back with `SENTINEL_LLM_PROVIDER=claude`. On the free tier Google may use prompts to
improve its models, so send only synthetic or non-sensitive data through it.

### Other LLM providers

Any OpenAI-style API works through one adapter: set three things in `.env` and run
`pip install "sentinel-observability[openai]"` (or `-e ".[openai]"` in this repository).

```bash
SENTINEL_LLM_PROVIDER=groq          # openai, azure, groq, openrouter, ollama or vllm
SENTINEL_LLM_MODEL=llama-3.3-70b-versatile
SENTINEL_LLM_API_KEY=gsk_...        # not needed for ollama and vllm
```

Each provider has its usual address (Ollama `http://localhost:11434/v1`, vLLM
`http://localhost:8000/v1`); `SENTINEL_LLM_BASE_URL` sets another one, and Azure needs it
(`https://<resource>.openai.azure.com/openai/v1/`). Reports ask for JSON that matches the report
schema; a server or model that can't do that is asked again with the prompt's own JSON
instructions. `SENTINEL_LLM_MODEL` and `SENTINEL_LLM_API_KEY` also work for Claude and Gemini.
Like Gemini's, these scores don't predict Claude's.

The dashboard shows the **health timeline**, an **incident feed** with the report and
**Approve / Reject (reason-coded) / Modify / Snooze / Undo** controls plus an action preview
(a real dry run: how many rows would move), and the **audit log** with a hash-chain integrity
check.

**What "Approve" does.** Approving runs the action (quarantine or a real re-run of that day)
after any required typed confirmation. A successful action moves the incident to **acted**,
not resolved: it is marked **resolved** only when the following runs show every anomaly in it
has cleared, judged by the same detection rules. A failed action leaves the incident awaiting
approval and is audited as `action_failed`. If the same symptom shows up again in the next run,
the action did not stop the fault and the incident goes back to awaiting approval. Only a re-run
is credited as a working fix (`fix_worked`); clean runs after a quarantine show that the source
recovered, not that the quarantine fixed it. Quarantining a stage also moves that run's rows
in every stage derived from it. Quarantine can be undone; a re-run cannot.

**Repeats, escalation and "Not a problem".** A symptom that continues on the next run is added
to its open incident, with no new alert. If it gets materially worse (2× the size, or a
higher severity), it opens a new incident with a fresh diagnosis, marked `escalated` and
linked to the old one in the audit log. Marking an incident *Not a problem* creates a 30-day
rule. The rule limits the metric's actual value, not its score: dismissing a +25% surge
(12,500 rows on a 10,000 baseline) silences surges up to 13,750 rows, never a bigger surge
and never a drop.

### Keep results in Postgres

By default Sentinel keeps its results (runs, metrics, incidents, the audit log, contracts) in
one DuckDB file, which one process writes at a time. For several pipelines, Airflow workers on
several machines, or a dashboard beside busy writers, keep them in Postgres instead:

```bash
pip install "sentinel-observability[postgres]"
export SENTINEL_DB_URL=postgresql://user:password@host/sentinel   # an empty database
sentinel copy-store --from data/sentinel.duckdb                   # optional: bring your history over
```

SQLAlchemy's form, `postgresql+psycopg://…` (as in Airflow's own settings), works too; any
other `scheme://` address is refused. `copy-store` copies into an empty store only, and checks
the audit chain afterwards. What changes on Postgres:

- Several processes and machines write at once. Sentinel's saves still take turns: one run is
  saved at a time, and it holds that turn while it writes its LLM report and posts to Slack.
  Viewing the dashboard doesn't wait for a run, but a decision there (approve, snooze, dismiss)
  is a save too: during a long report it waits for the run, and that dashboard's other page
  loads wait behind it.
- Incident memory stays in local files (`chroma_data/` in the home folder), so each machine
  has its own: a worker on another machine doesn't see the memories this one writes.
  Chroma, which keeps them, supports one writing process per folder. The dashboard and
  the runs both write to it (on a decision, and when an incident closes itself), so two
  processes writing at once can lose a memory. A failed memory write is logged and the
  decision or run still goes through.
- Sentinel keeps no copy of your rows, so quarantine isn't offered (`keep_rows=True` is refused,
  and the PaySim demo runs without it). Copied runs lose it too: their rows stay in the file.

## Security and operations

- **Action targets are allow-listed.** An action may only name a pipeline stage. LLM output
  is treated as untrusted data and an off-list target is replaced by the incident's stage
  (and recorded in the audit log). Quarantine/restore are single transactions.
- **Operator identity.** Every decision needs an operator name, recorded in the resolution
  and audit log. `sentinel dashboard` listens on this computer only; to share it, pass
  `--server.address=0.0.0.0` and set `SENTINEL_DASHBOARD_PASSWORD` to put it behind a shared
  password. This is a gate for a local or small-team deployment, not per-user auth: put
  a real SSO proxy in front for anything shared.
- **Tamper-evident audit log.** Each entry stores the SHA-256 of the previous entry; the
  Audit tab verifies the chain. It detects edits and deletions inside the log, not truncation
  of its tail (that needs an external anchor).
- **One writer at a time.** With the default DuckDB file, a single process writes. Don't run
  `seed_demo.py` / the evaluation against `data/sentinel.duckdb` while the dashboard has it
  open; the store reports a clear error if the file is locked.

## Evaluation

```bash
python -m evaluation.run_experiments   # labelled faults: matched P/R/F1 + FP trend (no key)
python -m evaluation.graduated         # honest degradation: threshold sweep + suppression loop
python -m evaluation.run_experiments --use-llm   # + attribution, report quality, memory ablation
```

**Labelled faults** (`run_experiments`, no-LLM): on the 11 injected faults, detection scores
**1.00 / 1.00 / 1.00** with **0** false positives — but these are *deliberately obvious*
(50% row-drops, 10× shifts), and a run only counts as a true positive when the **matching
check-type** fires (not just any anomaly). So the honest picture is the graduated study:

**Graduated degradation** (`evaluation.graduated` → `evaluation.plots`) — same detector, faults
injected at a range of magnitudes against a baseline with realistic ~2% volume variance.
Detection **degrades gracefully** as faults get subtler (green = detected, red = missed);
per-family recall: volume **0.67**, null **0.83**, distribution **0.86**:

![Detection vs. fault magnitude](docs/degradation_curve.png)

The precision/recall/F1 **vs. z-threshold** curve makes the operating point a visible trade-off:

![Precision/recall/F1 vs. z-threshold](docs/threshold_curve.png)

> **Why ship z = 3.0 when F1 peaks at z = 1.5?** By choice, not oversight: at z = 3 precision
> stays **1.00** (recall 0.67), so every alert is real — favouring precision over recall to avoid
> **alert fatigue**, consistent with the suggest-first philosophy. Lowering to z = 1.5 buys recall
> (0.89) but would start surfacing marginal blips.

**Learning loop** (real, no-LLM): a recurring benign +25% volume surge trips the volume check
every run; after one `not_a_problem` creates a `SuppressionRule` via the governance path, the
false-positive rate for that pattern drops **1.0 → 0.0** (`fp_trend = [1,0,0,0,0,0]`).

**LLM reasoning** (`run_experiments --use-llm`, `claude-sonnet-4-6` — `data/eval_results_llm.json`).
11 fault scenarios × 3 samples = 33 reports; 95% Wilson intervals; rubric scores are mean ± std
over the 3 samples:

| Metric | Result |
|---|---|
| **Root-cause attribution** (overall) | **0.82** (27/33), CI [0.66, 0.91] |
| By cause | data_source 1.00 · schema_change 1.00 · upstream_job 1.00 · infrastructure 1.00 · pipeline_logic **0.00** |
| **Attribution on operational-cause faults** | **3/3**, CI [0.44, 1.00] |
| **Report-quality rubric** (avg) | **0.81 ± 0.01** (root-cause 0.82 · severity 1.00 · evidence 1.00 · confidence-calibration 0.82 · action 0.52 ± 0.05) |
| **Memory-ablation lift** | **−0.05 ± 0.01** (0.81 with memory vs 0.86 without): root-cause equal (0.82), action worse with memory (0.52 vs 0.73) |

All 33 reports came back (`missing_reports = 0`).

**What changed since the 0.45 run.** The prompt now defines each `caused_by` category
(classify the trigger, not the remedy: an OOM is `infrastructure` even if the fix is code).
That moved schema changes, OOM/timeout/retry storms and upstream failures from 0% to 100%.

**Why `pipeline_logic` scored 0/6, and the fix.** The test was wrong, not just the model: both
"pipeline bugs" (a ×10 unit bug, duplicated rows) were injected into the raw batch *before*
the pipeline ran, so every stage showed them and the evidence really said "the source sent
this". Now a pipeline bug is injected inside a transform stage (`FaultSpec.params["at_stage"]`),
the same fault on the raw batch is labelled `data_source`, and each report carries
`signal_digest.origin` — where the symptom first appears, e.g. *"first appears at
cleaned_typed; upstream stages raw_transactions show no anomaly"* — plus a LINEAGE rule in the
prompt. The held-out set gained two raw-delivered twins, so always answering one way can't score.

Free quick check (`gemini-3.5-flash-lite`, **1 sample per scenario**, development only):
measured set **0.91** (10/11, pipeline_logic 1/2), held-out set **0.92** (12/13, pipeline_logic
2/2 and both raw twins correctly `data_source`). The remaining miss is the ×10 bug at
`cleaned_typed`: the evidence said "first appears at cleaned_typed" and flash-lite still
answered `data_source`. **The Claude numbers in the table above predate this change**; they
need a re-run before they describe the current prompt.

**Memory doesn't help yet.** With past incidents in the prompt, root cause is unchanged and
the suggested action gets worse: the model copies the action from a precedent that doesn't fit.
Treat memory as unproven until it beats the no-memory arm.

**Held-out check, not finished (Claude).** `--scenarios heldout` runs 13 variants written after the
definitions (other magnitudes, columns, stages, a column rename, and the two raw-delivered
twins). The first Claude attempt stopped after 33 of 77 calls when the API account ran out of
credit. The lineage change altered the system prompt, which is part of the cache key, so a
Claude re-run starts fresh. Answers are cached in `data/llm_cache`, so an interrupted run
resumes without paying again. Until it completes, the 0.82 above may be tuned to these scenarios.

### Silent bad data: what reaches the client

The faults above all break something visible: schema, volume, freshness or a declared rule.
The harder case is data that passes all of that and is still wrong.
`python -m evaluation.silent_faults` injects 10 such faults into the raw batch (no LLM):

Results with the client rules in `sentinel/intent/datasets/transactions.yaml` (see below):

| Fault | Steady volume | ±20% daily volume | Caught by |
|---|---|---|---|
| Balance arithmetic broken (20% rows) | ✅ | ✅ | rule `orig_balance_consistent` + drift |
| Zeros written instead of nulls (15%) | ✅ | ✅ | rule `orig_balance_consistent` + drift |
| Unit bug on 30% of amounts | ✅ | ✅ | both balance rules + drift on `amount` |
| Dest balance columns swapped | ✅ | ✅ | rule `dest_balance_consistent` |
| TRANSFER relabelled PAYMENT | ✅ | ✅ | drift on `type` |
| Fraud labels all zero | ✅ | ✅ | `mean_range.isFraud`, rule `flagged_implies_fraud` |
| Amounts rounded to 1,000 | ✅ | ✅ | both balance rules |
| Negative balances (5%) | ✅ | ✅ | rule `balances_non_negative` + drift |
| 5% of rows silently lost | ✅ | ❌ | volume z-score |
| 10% near-duplicates that dodge the unique key | ✅ | ❌ | volume z-score |
| **Total** | **10/10** | **8/10** | |

Before the client rules existed this was 7/10 and 5/10: the swap, the lost labels and the
rounding all passed. Read it this way. Statistical drift catches faults that move a watched
column's distribution, but it can't tell "shifted" from "wrong". The rules are what catch
meaning ("balances no longer add up") and they report by name. What still passes is a small
loss of rows or near-duplicates hidden inside normal volume noise; catching those needs a
source-side row count to reconcile against, which the demo pipeline doesn't have. And the
probe only checks faults we thought of: anything a contract doesn't state is still unchecked.

### Client rules in the data contract

The intent file can state what the *client* expects, not just shape and volume:

```yaml
row_rules:            # pandas expression per row; fraction of rows breaking it ≤ max_violation_pct
  - name: dest_balance_consistent
    expr: "abs(newbalanceDest - oldbalanceDest - amount) <= 250"
    max_violation_pct: 0.001
  - name: flagged_implies_fraud
    expr: "isFlaggedFraud <= isFraud"
    where: "type == 'TRANSFER'"   # optional: only rows matching this are checked
accepted_values:
  type: [CASH_IN, CASH_OUT, DEBIT, PAYMENT, TRANSFER]
mean_ranges:          # batch-level: e.g. the fraud label rate
  isFraud: {min: 0.001, max: 0.05}
event_time_column: step   # optional; never guessed from column names
```

A broken rule is a `validity` anomaly named `rule.<name>` with severity at least *high*. It
bypasses the baseline, so it fires on the first bad run. A rule that can't be evaluated
(bad syntax) is reported as a finding, not skipped silently. A contract entry naming a
column the dataset has never had (a typo such as `amout`) raises `contract.unknown_column`,
which names each bad entry and stays open until the file is fixed. A column that existed and
then disappeared is reported by the schema check instead. Rules are pandas expressions over
one batch, so the intent file is trusted config: only the data owner should edit it.

### Differential diagnosis (not generic fixes)

The reasoner is given a **failure-mode playbook** + pre-computed **signal digest** (current vs
baseline: volume, duration, retries, exit-code, schema-changed) and returns a **ranked
differential** — candidate causes, each with the discriminating signal and its *targeted* fix —
instead of one reflexive remedy. For an OOM (`exit 137`) with **stable input volume**:

> ❌ *Generic:* "enriched ran out of memory → increase memory allocation."
>
> ✅ *Differential:*
> - 🔴 **Memory leak / unbounded cache / runaway logging** — _exit 137 with stable row_count (9980 vs ~10000), memory grows independent of volume_ → **fix:** profile heap; cap/rotate logs, bound cache, stream instead of accumulate
> - 🟠 **Oversized broadcast / collect()** — _OOM hit early (3s)_ → **fix:** join on partitioned data instead of broadcasting a large table
> - 🟡 **Container memory genuinely too low** — _no volume growth_ → **fix:** _last resort only after ruling out the above_ — raise the limit

"Increase resources" is explicitly demoted to a last resort unless the evidence shows genuine
under-provisioning with stable input.

## Tests

```bash
pytest -q
```

Covers the end-to-end control loop, the action/governance round-trip
(quarantine + undo, suppression, gating, debounce), fast unit tests for the core
primitives (schema hash, z-score, PSI, severity mapping, gate policy), and
`tests/test_audit_fixes.py`: one regression test per audit finding (target allow-list,
transaction rollback, audit-chain tampering, auto-resolution, scoped suppression, one
incident per run, baseline exclusion, reporter failure modes, Slack escaping). CI runs
`ruff check .` and `pytest` on Python 3.11 and 3.12.

## Dataset

The pipeline generates **synthetic PaySim** mobile-money transactions in
[`sentinel/pipeline/ingest.py`](sentinel/pipeline/ingest.py) (deterministic per `day`) — no download required.
Stages monitored: `raw_transactions → cleaned_typed → enriched → fraud_scoring_features`.

## Real-world data

Two public sources, no API keys, run through the same `process_run` as the demo
(contracts: [`nyc311.yaml`](sentinel/intent/datasets/nyc311.yaml), [`wiki_rc.yaml`](sentinel/intent/datasets/wiki_rc.yaml)):

- **NYC 311 Service Requests** (NYC Open Data `erm2-nwe9`): daily batch, one run per complete
  NYC-local day. The feed lags about 2 days and loads in chunks, so a day is processed only once
  the next day holds at least half a normal day.
- **Wikimedia `recentchange`** (public Server-Sent Events, ~43 edits/s): live stream, one run per
  60 s wall-clock window. Only event type, wiki, namespace, bot/minor flags, page lengths and
  timestamps are stored: never user names (IP addresses for anonymous edits), titles or comments.

```bash
# Each dataset/period gets its own DB: baselines are the newest 30 runs, so mixing periods would compare unrelated days.
SENTINEL_DB_URL=data/real.duckdb sentinel try nyc311 --from 2026-10-08 --to 2026-12-06
SENTINEL_DB_URL=data/real.duckdb sentinel try nyc311 --watch     # hourly: new days + overdue alerts
SENTINEL_DB_URL=data/wiki.duckdb sentinel try wiki_rc --window 60 --minutes 30
SENTINEL_DB_URL=data/real.duckdb sentinel try nyc311 --report    # alerts per run/check + data/real_alerts_nyc311.csv
sentinel try nyc311 --from 2026-11-01 --to 2026-11-01 --fault column_null:complaint_type  # labelled test fault
```

`--llm` adds an LLM report per new incident (off by default). Re-running a range adds no runs.
API 503s are retried and counted as the ingest job's retries.

**What it found** (run on 9 Dec 2026). The alerts were **not judged** by a person: the numbers
below are alert rates, not false-alarm rates (the CSV has an empty `verdict` column for that).

| Run | Days | Incidents | What they were |
|---|---|---|---|
| 2026-10-08 … 12-06 | 60 | 14 (0.23/day) | **Source renamed a category**: `HEAT/HOT WATER` → `Heat/Hot Water` between 22 Nov and 1 Dec (critical shift 24–26 Nov). Heating-season cold snaps (12–13 Nov). 6 weekend shifts (5 in complaint mix, 1 in agency). Slow ingests on 4 days (Socrata 503 retries; 2 of them also weekend shifts). 1 day with 2% of requests closed before they were opened. |
| Wikimedia stream, 30 × 60 s windows | 30 | 0 | 2,022–3,265 events per window, 0.07–0.25 s to process each. Wikimedia dropped the connection once; the stream resumed from the last event id with no gap and no duplicate alert. |
| Hurricane Ida replay, 2021-07-25 … 09-08 | 46 | 12 (0.26/day) | **Ida caught on both days**: 1 Sep, complaint mix shifts to Sewer (16%); 2 Sep, volume 15,205 vs ~9,188 expected (both critical). 9 weekend complaint-mix shifts. 1 day with 1.04% of requests closed before they were opened. |

**Weekend baselines** (added after the run above). Weekend noise complaints were the largest group
of those alerts (15 of 26). NYC 311 now compares a weekend day only with earlier weekend days, and
a weekday only with weekdays (`weekend_baseline_tz` in the contract). Replaying the same cached
days into fresh DBs, before and after:

| Replay | Incidents before | After | Weekend incidents before → after |
|---|---|---|---|
| 2026-10-08 … 12-06 | 6 | 3 | 3 → 0 |
| Ida, 2021-07-25 … 09-08 | 11 | 5 | 8 → 1 |

Ida is still caught on 1 and 2 Sep. Two alerts are new: 22 Aug 2021, the Sunday Tropical Storm Henri
reached NYC (complaint mix and agency shift), and 7 Sep, still about 25% above a normal weekday after
Ida. A replay has no slow-ingest alerts, so it shows fewer incidents than the live run in the table.

Known limits:
- **Weekend baselines:** a weekend day needs 5 earlier weekend days (about 3 weeks of runs) before
  its statistical checks run. Public holidays count as weekdays.
- **Overdue days:** `--watch` records one `late-YYYY-MM-DD` placeholder when a day is still not
  complete at D+4 12:00 NYC. The placeholder never counts as D's data: D is still processed when it
  arrives, and is checked only against days before it. The incident closes after 3 clean runs
  processed after it (D's own run counts).
- **Reproducing the numbers:** downloaded days are cached in `data/real/nyc311/`. A replay from
  the cache into a fresh DB gives the replay numbers above, not the live run's: the slow-ingest
  alerts need a slow download, and fixes made since 9 Dec changed some checks.
- **Test faults:** a `--fault` run is a test probe. It never replaces the day's real run or enters a
  baseline, and its incident closes only after 3 clean runs processed after it.
- **Older DB files** are upgraded in place the first time this version opens them (times become
  UTC moments; each run gets its period and attempt). Older branches can still read and write
  an upgraded file. Copy `data/` first if you want to keep the old format.
- **Dashboard:** Re-run works for the demo pipeline (it regenerates PaySim data) and for Airflow
  DAG runs (it clears a task); other runs show it greyed out with the reason. Real days of the
  samples are re-processed with `sentinel try`. The health page shows the demo data only.
- **Wikimedia reconnects:** after a dropped connection the stream resumes from the last event id
  and replays what was missed. Replays are de-duplicated, but they all land in one window, so
  that window is larger than normal.

## Environment variables

| Variable | Required for | Default |
|----------|--------------|---------|
| `SENTINEL_LLM_PROVIDER` | `claude`, `gemini` (development only), or an OpenAI-style API: `openai`, `azure`, `groq`, `openrouter`, `ollama`, `vllm` | `claude` |
| `SENTINEL_LLM_MODEL` | model for incident reports (required for the OpenAI-style providers) | the provider's model below |
| `SENTINEL_LLM_API_KEY` | key for that provider (`--use-llm`, dashboard LLM reports) | the provider's key below |
| `SENTINEL_LLM_BASE_URL` | another address for an OpenAI-style provider (required for `azure`) | the provider's usual one |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL` | Claude, when the `SENTINEL_LLM_*` ones are empty | — / `claude-sonnet-4-6` |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | Gemini, when the `SENTINEL_LLM_*` ones are empty | — / `gemini-3.5-flash-lite` |
| `SLACK_WEBHOOK_URL` | Slack routing of high/critical incidents | disabled |
| `SENTINEL_HOME` | folder that holds `.env`, `data/`, memory and `contracts/` (set it in the shell, not in `.env`) | the folder Sentinel runs from |
| `SENTINEL_CONTRACTS_DIR` | where `load_intent("<name>")` looks before the built-in contracts (a path to a `.yaml` file also works) | `contracts/` in the home folder |
| `SENTINEL_DB_URL` | where Sentinel keeps its results: a DuckDB file (relative paths resolve from the home folder) or a `postgresql://` (or `postgresql+psycopg://`) URL | `data/sentinel.duckdb` |
| `SENTINEL_WAREHOUSE_URL` | `sentinel observe-dbt`'s warehouse when `--warehouse` is left out; keeps a password off the command line | — |
| `SENTINEL_DBT_MAX_ROWS` | the most rows of one dbt model read into memory; a bigger model isn't measured (a low warning instead) | `5000000` |
| `SENTINEL_BIGQUERY_MAX_BYTES` | the most bytes one BigQuery model read may bill; a bigger model isn't read | `10000000000` (10 GB) |
| `SENTINEL_DASHBOARD_PASSWORD` | optional shared password for the dashboard | disabled |
| `MEMORY_MAX_DISTANCE` | drop retrieved past incidents farther than this | `1.2` |
| `AIRFLOW_API_URL` / `AIRFLOW_USERNAME` / `AIRFLOW_PASSWORD` | the Airflow adapter: read task states, clear a task on an approved re-run | — |
| `AIRFLOW_UI_URL` | where the dashboard's incident links open Airflow's UI | `AIRFLOW_API_URL` |
| `SOCRATA_APP_TOKEN` | optional NYC Open Data app token (fewer throttled 311 requests) | none |
| `SENTINEL_WIKI_UA` | User-Agent for the Wikimedia stream (add your contact details) | generic, no personal data |

## Limitations

- **Evaluation is synthetic.** The evaluation numbers come from a synthetic PaySim-style generator
  and injected faults. The real-data runs above report alert rates whose alerts were not judged.
- **Small evaluation.** 11 labelled fault scenarios; the confidence intervals are wide, and
  the report-quality rubric is a keyword heuristic, not human grading.
- **One writer at a time.** With the default DuckDB file, one process writes Sentinel's results
  at a time: the dashboard waits a few seconds for a writer and `observe` up to a minute,
  which is fine for one pipeline. On Postgres many processes write at once, but their saves
  still take turns, one run at a time across all datasets, and a run holds its turn while it
  writes its LLM report, so a dashboard decision can wait that long. The dashboard is a
  Streamlit app, not a multi-user service.
- **dbt: whole tables.** Each built model's table is read whole into pandas, on every warehouse.
  An incremental model's table holds its whole history, so each build reads all of it, and on
  BigQuery that is billed every build. The caps (`SENTINEL_DBT_MAX_ROWS`,
  `SENTINEL_BIGQUERY_MAX_BYTES`) skip a model that is too big instead of failing the run.
  Computing the numbers inside the warehouse would remove this limit.
- **No changes in your warehouse.** Quarantine moves rows only in Sentinel's own store, so it
  needs `keep_rows=True`; Sentinel never deletes or moves rows in a dbt warehouse.
- **Two executable actions.** `quarantine_batch` and `rerun_job` (the demo pipeline's re-run,
  or clearing a task in an Airflow DAG run). `backfill` is defined but blocked until it has an
  executor. `observe_run` keeps no copy of your rows unless you pass `keep_rows=True`, so there
  is nothing to quarantine; runs from anywhere but the demo and Airflow show re-run greyed out,
  with the reason.
- **Airflow:** a re-run counts one retry on the cleared task (clearing raises its try number).
  For a reschedule sensor, Airflow's API reports only the last poke's duration, so give
  sensors no time limit in `job_limits`.
- **Only what the contract states is checked.** Client rules catch meaning-level faults
  (see *Silent bad data*: 8/10 under realistic noise), but someone has to write them. A
  small loss of rows or near-duplicates inside normal volume noise still pass.
- **Freshness needs a timestamp.** If a batch carries no event time, freshness is reported
  as unknown and that check is skipped.

## Docs

- [docs/architecture.md](docs/architecture.md) — Mermaid diagrams (six layers + operating loop)
- [docs/writeup.md](docs/writeup.md) — design rationale, evaluation results, documented failure cases, trade-offs

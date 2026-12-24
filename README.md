# Sentinel

[![tests](https://github.com/Lokeshloki1219/sentinel-data-observability/actions/workflows/tests.yml/badge.svg)](https://github.com/Lokeshloki1219/sentinel-data-observability/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![python: 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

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

![The Sentinel web app on sample data: customer_id is empty in every row of cleaned_orders. It shows the likely cause, the decision to quarantine the rows or answer another way, and a chart of the null rate jumping from 0% to 100%.](site/src/assets/app/incident-light.webp)

> _The web app (`sentinel web`) on sample data: what broke, the likely cause, and your decision._

![Sentinel demo: every job in a run succeeds but raw_transactions gets 4,000 rows instead of about 9,900; Sentinel groups the symptoms into one incident, the LLM traces it to a partial batch from the source, a person approves quarantining it, and the incident closes after three clean runs. It ends with Sentinel flagging Hurricane Ida in real NYC 311 data.](docs/demo.gif)

> _One detection, followed round the loop. Every job in a `transactions` run exits 0, but
> `raw_transactions` gets 4,000 rows where ~9,900 is normal. Sentinel groups the symptoms into one
> incident, the LLM traces it to a partial batch from the source (82% confidence), a person approves
> quarantining the batch, and the incident closes after three clean runs. The detection, numbers
> and diagnosis come from a real run; the approval and the runs after it show what happens next.
> The last scene is real NYC 311 data, where Sentinel flagged Hurricane Ida.
> [Sharper MP4](docs/demo.mp4)._
>
> _Try it with `python scripts/seed_demo.py --fresh` → `sentinel web`; the
> **Pipeline** page maps each run and marks where it broke._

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

## The pipeline, stage by stage

The web app's **Pipeline** page maps each run: which step feeds which, where it broke, and which later
steps are built from that. On the demo dataset, click
**Run a batch** (optionally injecting any fault) to watch Sentinel find it.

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
# 1. Create the environment and install (Python 3.11 or newer)
python -m venv .venv
.venv\Scripts\activate        # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"     # add ",viz" to regenerate the charts

# 2. (optional) configure — only needed for LLM reports / Slack
copy .env.example .env      # macOS/Linux: cp; set ANTHROPIC_API_KEY and/or SLACK_WEBHOOK_URL

# 3. Build the web app's screens (Node 22 or newer; a pip install from PyPI has them already)
cd web
npm ci
npm run build
cd ..

# 4. Seed the live DB (no API key needed)
python scripts/seed_demo.py --fresh

# 5. Launch the web app
sentinel web
```

Install it into your own project, then try it on a public sample (needs internet access):

```bash
pip install "sentinel-observability[all]"
sentinel try nyc311 --from 2026-11-01 --to 2026-11-14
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

Then open `sentinel web` to see the incidents and approve or reject the suggested actions.

`observe_run` keeps no copy of your rows unless you pass `keep_rows=True`, which quarantine needs.

`sentinel web` opens with a private link, or with accounts for a team. Its screens come built into the PyPI release. For a git install, run
`npm ci && npm run build` in `web/` first, then `pip install -e ".[web]"`.

dbt, Airflow, Postgres, other LLM providers, every setting and the limits are in the
**[full docs](https://lokeshloki1219.github.io/sentinel-data-observability/docs/)**.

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

Results with the client rules in `sentinel/intent/datasets/transactions.yaml` (see [contract fields](https://lokeshloki1219.github.io/sentinel-data-observability/docs/reference/contract-fields/)):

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
`ruff check .` and `pytest` on Python 3.11 to 3.14.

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
- **Web app:** Re-run works for the demo pipeline (it regenerates PaySim data) and for Airflow
  DAG runs (it clears a task); other runs say why it isn't offered. Real days of the
  samples are re-processed with `sentinel try`.
- **Wikimedia reconnects:** after a dropped connection the stream resumes from the last event id
  and replays what was missed. Replays are de-duplicated, but they all land in one window, so
  that window is larger than normal.

## Docs

- [Full docs](https://lokeshloki1219.github.io/sentinel-data-observability/docs/): guides, concepts, settings, commands, security, limitations
- [Try it on your pipeline](https://lokeshloki1219.github.io/sentinel-data-observability/docs/try-on-your-pipeline/): a one-week trial on one dataset, then a [trial report](https://github.com/Lokeshloki1219/sentinel-data-observability/issues/new?template=trial-report.yml)
- [docs/architecture.md](docs/architecture.md) — Mermaid diagrams (six layers + operating loop)
- [docs/writeup.md](docs/writeup.md) — design rationale, evaluation results, documented failure cases, trade-offs

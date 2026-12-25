---
title: What Sentinel detects
description: The data checks, the pipeline checks, and how Sentinel correlates them.
---

Sentinel watches two signal streams per stage: the data produced (data errors) and the job that produced it (pipeline errors). Then it correlates them.

| Stream | Check | Catches | How |
|---|---|---|---|
| Data | **Freshness** | late / stale data | `freshness_minutes` > SLA |
| Data | **Volume** | too few / too many rows | rolling z‑score ≥ 3 or outside bounds |
| Data | **Null‑rate** | completeness spikes | per‑column threshold or z ≥ 3 |
| Data | **Schema** | column added / removed / retyped | schema‑hash diff |
| Data | **Distribution** | value drift | PSI ≥ 0.2 / median z ≥ 3 |
| Data | **Validity / range** | impossible values (negatives, sensor spikes) | min/max vs configured range |
| Data | **Uniqueness** | duplicate rows / non‑idempotent retries | duplicate‑rate on a key |
| Pipeline | **OOM** | out‑of‑memory kill | job failed, exit code 137 |
| Pipeline | **Timeout** | hung / over‑SLA job | exit 124 or duration > SLA |
| Pipeline | **Slow / compute** | compute pressure, skew | duration z‑score spike |
| Pipeline | **Retry storm** | API throttling (429), instability | retries over ceiling |
| Pipeline | **Job failed / skipped** | upstream failure | orchestrator status (`failed`, `skipped`, `upstream_failed`) |
| Pipeline | **Missing run** | a pipeline that stopped, or was never started | nothing recorded `late_after_minutes` after `expected_schedule_cron`; needs the web app running or [`sentinel check-late`](/sentinel-data-observability/docs/reference/cli/#sentinel-check-late) |
| Yours | **External checks** | anything your own tests catch (e.g. dbt tests) | `fail`/`error` → high, `warn` → low |

Operational signals are read from the job's `status / duration / retries / exit_code`, the way a real orchestrator (Prefect, Airflow, Spark) exposes them. Every job is checked, also a job that produces no table (a fetch, a sensor, a dbt task), against that job's own history in the same dataset.

Validity, uniqueness and the operational checks extend the spec's normative five. They are additive and opt-in through the contract.

## Correlation

When an upstream job failure causes a downstream data fault, Sentinel flags both. It groups them into one incident (most upstream stage first) and gives the LLM every symptom plus the jobs' operational signals, so it can name the failing job rather than the data.

How well it labels that cause is measured in the evaluation, and is currently the weak spot.

## Client rules

A broken contract rule is a `validity` anomaly named `rule.<name>` with severity at least high. It bypasses the baseline, so it fires on the first bad run. A rule that can't be evaluated (bad syntax) is reported as a finding, not skipped silently.

A contract entry naming a column the dataset has never had (a typo such as `amout`) raises `contract.unknown_column`. It names each bad entry and stays open until the file is fixed. A column that existed and then disappeared is reported by the schema check instead.

## Out of scope

Sentinel does not cover streaming-runtime failures (backpressure, poison pills, rebalance storms), orchestration-engine problems (circular DAGs), or subtle in-range hardware corruption. It complements crash-monitoring tools such as Datadog and PagerDuty. It catches silent data failures and correlates them with job state, rather than re-alerting infrastructure crashes.

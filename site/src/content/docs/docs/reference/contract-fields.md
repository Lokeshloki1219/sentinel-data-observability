---
title: Contract fields
description: Every key a Sentinel contract file accepts, with its meaning and default.
---

A contract is a YAML file. Only `dataset` and `owner` are required. Every other field is optional, and most checks run only when their field is set. The freshness check runs by default (60 minutes) unless you set `freshness_sla_minutes` to `0`. See [contracts](/sentinel-data-observability/docs/concepts/contracts/) for how they fit together.

| Field | Meaning | Default |
|---|---|---|
| `dataset` | The dataset's name (required). | — |
| `owner` | Who owns the data (required). | — |
| `consumers` | Teams that use the data. | none |
| `criticality` | `low`, `medium`, `high` or `critical`. High and critical raise the approval gate. | `medium` |
| `expected_schedule_cron` | When a run is due: five cron fields such as `0 6 * * *`, or `@daily` and the like. When no run comes, [`sentinel check-late`](/sentinel-data-observability/docs/reference/cli/#sentinel-check-late) or the running web app opens an incident. | not watched |
| `schedule_tz` | The time zone of `expected_schedule_cron`, for example `America/New_York`. | `UTC` |
| `late_after_minutes` | How long after it is due a run may still be recorded. Set it longer than your slowest normal run takes, because a run is recorded when it ends. | `60` |
| `freshness_sla_minutes` | How old the newest data may be. `0` turns the check off. | `60` |
| `key_columns` | Columns that drive null-rate and distribution checks. | none |
| `accepted_null_pct` | Per-column null tolerance, a fraction from 0 to 1. | none |
| `expected_volume` | `min_rows` and `max_rows` for a batch. | none |
| `expected_ranges` | Per-column `min` and `max` values (validity check). | none |
| `unique_key` | Columns a row must be unique on (uniqueness check). Checked in the stages that have all of them. | none |
| `max_duration_seconds` | Longest a job may run (timeout check). Above 0. | none |
| `max_retries` | Most retries a job may use (retry-storm check). 0 or more. | none |
| `job_limits` | Per-job `max_duration_seconds` and `max_retries` for jobs that are not data stages. Other jobs are only checked for failing. | none |
| `event_time_column` | The column that holds business time, used for freshness. Never guessed from column names. | a datetime column |
| `event_time_hours_since` | When `event_time_column` counts hours since a moment, that moment. A plain date means midnight UTC. | none |
| `row_rules` | Business rules: a `name`, a pandas `expr`, an optional `where`, and `max_violation_pct` (0 to 1, default `0`). Names must be unique. An empty value makes most comparisons false, so its row counts as breaking the rule; leave such rows out with `where`. | none |
| `accepted_values` | Per-column list of allowed values. | none |
| `mean_ranges` | Per-column `min` and `max` for a batch's mean, for example a fraud label rate. | none |
| `weekend_baseline_tz` | A time zone. Daily datasets then compare a weekend day only with earlier weekend days, and a weekday only with weekdays. Leave the key out for off. | none |

## Examples

```yaml
job_limits:
  fetch_311_day: {max_duration_seconds: 600, max_retries: 3}
```

Sentinel rejects a contract at load time if a range has `min` above `max`, a null fraction is outside 0 to 1, the time zone is unknown, or a setting's name is not one of these (a misspelled name would otherwise turn its check off).

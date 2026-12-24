---
title: Actions and approval
description: The two actions Sentinel can run, and the gate each one passes first.
---

Sentinel never changes anything on its own. It proposes an action, and a person approves it.

## The actions

| Action | What it does | Reversible |
|---|---|---|
| `quarantine_batch` | Moves a run's rows aside, in Sentinel's own store | Yes |
| `rerun_job` | Re-runs that day in the demo pipeline, or clears a task in an Airflow DAG run | No |

`backfill` is defined but blocked until it has an executor. Only actions in the registry can ever be proposed or run.

## Gates

Each action has a default gate. Sentinel raises it for important datasets:

- A medium-risk action on a `high` or `critical` dataset needs a typed confirmation.
- A safe action on a `critical` dataset needs a typed confirmation too.
- A blocked action is never run.

## What "Approve" does

Approving runs the action, after any required typed confirmation.

- A successful action moves the incident to **acted**, not resolved. It is marked **resolved** only when the following runs show every anomaly in it has cleared, judged by the same detection rules.
- A failed action leaves the incident awaiting approval and is audited as `action_failed`.
- If the same symptom shows up again in the next run, the action did not stop the fault. The incident goes back to awaiting approval.
- Only a re-run is credited as a working fix (`fix_worked`). Clean runs after a quarantine show the source recovered, not that the quarantine fixed it.
- Quarantining a stage also moves that run's rows in every stage derived from it. Quarantine can be undone. A re-run cannot.

## Repeats, escalation and "Not a problem"

A symptom that continues on the next run is added to its open incident, with no new alert. If it gets materially worse (twice the size, or a higher severity), it opens a new incident with a fresh diagnosis, marked `escalated` and linked to the old one in the audit log.

Marking an incident "Not a problem" creates a 30-day rule. The rule limits the metric's actual value, not its score. Dismissing a +25% surge (12,500 rows on a 10,000 baseline) silences surges up to 13,750 rows, never a bigger surge and never a drop.

## The web app

The [web app](/sentinel-data-observability/docs/guides/web-app/) shows each incident with its report and these decisions: preview and approve a fix, Not a problem, Wrong diagnosis, Fix by hand, Snooze, and Undo. The preview is a real dry run: it counts the rows that would move.

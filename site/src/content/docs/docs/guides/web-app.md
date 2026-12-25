---
title: Web app
description: Handle incidents, check your data and see your pipeline in the web app. Then give your team accounts and serve it over HTTPS.
---

The web app is where you look over incidents, decide on them, and check the data and the pipeline behind them. It needs one extra:

```bash
pip install 'sentinel-observability[web]'
sentinel web
```

## Handle an incident

**Incidents** lists what needs attention, the most serious first. Open one to see what broke, the likely cause if an [LLM is set up](/sentinel-data-observability/docs/guides/ai-providers/), and the decision:

- **Preview** the suggested fix, then approve it. The preview counts the rows that would move, or names the task that would run again. A critical dataset asks you to type the incident's id.
- **Not a problem** closes it and adds a 30-day rule for that metric.
- **Wrong diagnosis** rejects the cause. **Fix by hand** marks it as yours to fix.
- **Snooze** brings it back in 24 hours.

An approved incident moves to **Confirming** and is resolved when later runs are clean. See [actions and approval](/sentinel-data-observability/docs/concepts/actions-and-approval/).

While it is up, the app also looks every 5 minutes for runs that never came, for contracts with an [`expected_schedule_cron`](/sentinel-data-observability/docs/reference/contract-fields/).

## Check the data

**Data** shows each step of the last run: the measure that broke against its expected range, then the rest in a table, beside what your contract expects. A new dataset says "Learning" until it has 5 runs to compare with.

## See the pipeline

**Pipeline** draws your jobs and tables with the links between them. It marks the step where the problem started and the steps it feeds. Airflow and dbt send those links. From plain Python, name them in [`upstream_jobs`](/sentinel-data-observability/docs/guides/plain-python/#the-pipeline-map).

**Audit** lists every alert, decision and fix by day, and checks that no entry was changed.

## The private link

With no accounts, it prints a link such as `Open http://127.0.0.1:8600/?key=...` and opens it when the host is this computer. The key changes at every start, so the link from yesterday no longer works. Anyone who holds the link can use the app, so treat it like a password. `sentinel web new-key` makes a new key without a restart and ends the old sessions.

## Accounts

Add an account and the link stops working. The app then asks everyone to sign in. If you remove every account, the app stays closed until you start it with `--no-accounts`; that brings the private link back.

```bash
sentinel web add-user ana          # asks for the password twice
sentinel web reset-password ana
sentinel web remove-user ana       # also ends ana's sessions
sentinel web list-users
```

Names use `a-z`, `0-9`, `.`, `_` and `-`. Passwords have at least 12 characters. Every change is written to the audit log. See [the CLI reference](/sentinel-data-observability/docs/reference/cli/) for every option.

## HTTPS

On this computer, plain HTTP is fine. On a network address (`--host 0.0.0.0`, for example) `sentinel web` refuses to start unless you pick one of these:

- `--cert` and `--key`: Sentinel serves HTTPS itself.
- `--public-url https://sentinel.example.com`: a proxy in front of Sentinel does the HTTPS. Cookies become secure.
- `--insecure`: plain HTTP on the network. Use it only on a network you trust.

Add `--allowed-host` for any other name people use to reach the app.

To have Slack alerts link to an incident, set `SENTINEL_WEB_URL` to the address people use, such as `https://sentinel.example.com`. See [settings](/sentinel-data-observability/docs/reference/settings/).

## One worker

Run one `sentinel web` process against one store. It uses one worker on purpose: its locks live inside that process. Do not start a second copy, and do not raise the worker count behind a proxy.

## What an approval can do

Quarantine moves rows only in Sentinel's own store. A re-run starts your own Airflow task again, and that task may write to your warehouse. Every account, and anyone who holds the private link, can approve both. There are no roles. Give an account only to people you would trust to run those fixes yourself, and keep the link and the address private. The audit log records who approved what.

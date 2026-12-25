---
title: Changelog
description: What changed in each Sentinel release.
---

## Unreleased

**Changes to know before you upgrade**

- When an Airflow task fails, Sentinel reads why from the task's log, stores it with the run, shows it on the incident page and sends it to your AI provider for the report. It can quote a value from your data. Passwords written in the usual ways are hidden in it, and it is cut to 500 characters. An Airflow user that can't read task logs keeps it out.
- A job counts as slow only when it takes at least 5 seconds more than usual, and at least twice as long. Before, one extra second was enough, so warehouse steps of a second or two raised false alarms. Set `max_duration_seconds` to catch smaller slowdowns.
- `expected_schedule_cron` now does something. If a contract has one, the running web app alerts when a run is more than an hour late. Set `late_after_minutes` if your runs take longer than that, and `schedule_tz` if the schedule is not in UTC. A contract file whose schedule can't be read is refused; before, any text was accepted.

**New**

- Sentinel notices a run that never came. Before, a pipeline that stopped raised nothing. Put [`expected_schedule_cron`](/sentinel-data-observability/docs/reference/contract-fields/) in the contract, and keep `sentinel web` running or run [`sentinel check-late`](/sentinel-data-observability/docs/reference/cli/#sentinel-check-late) every few minutes. Runs from before the upgrade count as recorded at the upgrade.

**Fixes**

- Decimal columns, such as money from Spark or Postgres, are checked as numbers in `observe_run`. Before, they were treated as text, so a shift in their values could be missed without a warning, and pandas' Arrow decimals stopped the run. Drift checks on such a column start again and need 5 new runs. A drift incident that is already open on one won't close by itself, so close it by hand. dbt builds were not affected.
- The incident page shows why a job failed, also without AI reports: a dbt model's error, an Airflow task's, or the `error_message` you pass.
- Passwords given as options of a command, such as `--password x` or `curl -u user:x`, are hidden in error messages too.
- The web app asks for your name once, in one place. Before, a second box appeared when you decided, and the name had to be saved twice.
- An incident says when Sentinel could not keep its rows, for example because a column was added.
- The AI settings page says that a key alone writes no reports, and how to ask for them.
- The Audit page says that the check can't tell if the newest entries were removed or rewritten.

## v0.1.4

**Changes to know before you upgrade**

- The Streamlit dashboard is gone; the web app replaces it. `sentinel dashboard` now only says to run `sentinel web`. The `dashboard` extra still installs and gives you the web app. `SENTINEL_DASHBOARD_PASSWORD` does nothing any more: `sentinel web` opens with a private link, or with an account for each person.
- The Docker example serves the web app at `http://localhost:8600` instead of the dashboard on port 8501. Its README says how to get in.
- A contract file with a setting Sentinel doesn't know, such as `expected_range` for `expected_ranges`, is refused, and the error names it. Before, it was ignored without a word, and its check never ran.
- `observe_run` posts high and critical incidents to Slack when `SLACK_WEBHOOK_URL` is set, as the settings page says. Before, it needed `slack_webhook=`. Pass `slack_webhook=""` to post nothing.
- When a dbt model fails, dbt's error message is stored with the run and sent to your AI provider for the report. It can quote a value from your data. Passwords written in the usual ways are hidden in it, and it is cut to 500 characters.

**New**

- The web app has new Data, Pipeline, Audit and AI settings pages. Data shows what is outside its range first. Pipeline draws each run and marks where it broke. Audit checks its own chain. AI settings says how to turn reports on.
- `OperationalSignals` takes an `error_message`, so the AI report can say why a job failed instead of guessing from its exit code.
- For a problem in a column, the AI sees that column's median, empty share and top values at every measured stage.
- The web app's incident page shows the run: its period and attempt, links to Airflow, its jobs, and the dbt tests that did not pass.
- The incident page lists every signal with what was observed and expected, also those with no chart.
- A fix can be approved on another stage or job of the run, not only the incident's own.
- The incident list has a severity filter and an All view.

**Fixes**

- The README's links and pictures work on PyPI. Before, they pointed at pages that don't exist there.
- An AI report can raise an incident's severity but no longer lower it below what the rules say. Before, a "low" from the AI could stop the Slack alert of a critical incident.
- A failed Slack post no longer writes the webhook's address to the log.
- Contracts match column names in any case, so they work with Snowflake, which names columns in capitals.
- A page opened before someone else's decision can no longer approve a fix. It asks you to look again.
- The web app still offers Undo after a reload.
- A suggested re-run that Sentinel can't start no longer leaves the incident waiting for approval, and quarantine is refused when none of the rows were kept.
- The audit check also notices a changed time or id. It still can't notice that the newest entries were removed.
- The web app's incident list updates right after a decision, not up to 10 seconds later.
- `sentinel try wiki_rc --window` scales the contract's row limits to the window, so a short window no longer raises a false alarm.
- When the mix of a column's values shifts, the incident page names the three largest shares instead of listing every value.
- In the web app's pipeline, a job that was skipped or never ran no longer shows as OK.
- When nothing before a stage was measured, or that stage's own job failed, the AI is no longer told that the data arrived broken. A column that changes at a transform is no longer described to it as a transform bug.
- A report that blames a code bug or a changed column no longer suggests a re-run, which would repeat the problem. It suggests a fix by hand, unless a job failed without an error text: then the code bug is only a guess. You can still choose a re-run yourself. The web app lists a re-run that the report didn't suggest last.
- An infinite value in a watched column is recorded and raises an alert. Before, the whole run failed and nothing was saved.
- When the AI report can't be saved, for example because the database connection dropped, the Slack alert is still sent.
- Row rules work on dbt columns with an empty value. Before, one empty value stopped the rule.
- `accepted_values: [1, 2]` no longer reports every row when the column has an empty value.
- `expected_ranges` also checks numbers kept as text or `Decimal`. When a column has values but none is a number, a medium alert says so from the second run in a row.
- A `unique_key` of several columns is checked only in stages that have all of them. Before, a stage with one of the columns could report false duplicates.
- An empty value, or an empty day, no longer looks like a changed column type.
- A Slack alert without an AI report says what broke. Texts longer than Slack allows are cut, instead of Slack refusing the alert.
- Two columns with the same name give an error that names them.
- Wrong passwords sent at the same time no longer skip the web app's sign-in wait: one try at a time for each name and address. Expired sign-ins are deleted.
- `sentinel observe-dbt` lets go of the DuckDB store while it reads the warehouse, so the web app stays usable.
- A run no longer re-checks the open incidents of every other dataset.

## v0.1.3

**Fixes**

- Incident memory works again on a new install. tokenizers 1.0 removed a function that ChromaDB's embedder calls, so every search and save of a past incident failed without a visible error, and AI reports lost their similar past incidents. The `memory` extra now needs tokenizers below 1.0.
- In the web app, an incident marked "fix by hand" now shows under Confirming, not Closed: Sentinel closes it after the clean runs. The note written with it shows in the timeline.
- In the web app, the incident you have open keeps its row in the list with its new status after you decide on it. Before, the row kept the old status.
- The web app's quarantine button names every stage its row count includes, for example "Quarantine 1,204 rows in cleaned and enriched".
- After an API error such as a bad key, the AI report is not tried a second time.

**New**

- `incident.severity`: the AI report's severity, or else the most severe problem's.
- On Airflow 2, the Airflow adapter says it needs Airflow 3, instead of failing with "404 Not Found".
- The web app's incident page shows the kind of cause, the possible causes with what to check and how to fix each, and why the suggested action was chosen.
- The web app has a Snoozed tab.
- The AI gets this run's row count at every stage and the day the data covers. In a check on the built-in fault scenarios with Gemini, it named the right kind of cause in 29 of 33 reports, up from 27.
- The Audit page's detail button switches between Show and Hide. In the alerts CSV of `sentinel try`, a distribution is written as its three largest shares.

## v0.1.2

**Fixes**

- Installs on Python 3.13 and 3.14. Before, pip there answered "No matching distribution found for sentinel-observability". Sentinel now needs Python 3.11 or newer, and CI tests 3.11 to 3.14.
- Several threads that each open a store on the same DuckDB file now take turns. Before, all but one could fail with "write-write conflict".
- A different schema change on the next run opens its own incident. Before, it was filed under the open incident of the first change, with no new alert. The same broken schema still attaches to its incident.
- `observe_run` refuses a stage that is not a pandas DataFrame with a clear error, for example a Polars table: convert it with `.to_pandas()`.
- `sentinel observe-dbt` prints each problem with its own stage.

**Changes**

- On a dataset's first 10 runs, a shift in a column's median alerts only when it shows on two runs in a row. Unchanged data raised a false alert on 0.8% of those runs; now 0.1%. A lasting shift alerts one run later, and a one-day shift in those runs is not alerted. Other checks are unchanged.
- The dbt guide says to pass `--dbt-exit $LASTEXITCODE` in PowerShell.

## v0.1.1

**Fixes**

- A range in `expected_ranges` is now checked even when its column is not in `key_columns`. Before, such a range was silently skipped, as in the README's example contract.
- A re-run handler that answers `{"success": False}` instead of raising is now recorded as a failed action, not a success.
- `pip install "sentinel-observability[all]"` now includes the web app, so `sentinel web` works after it. Without the `web` extra, `sentinel web` says which extra to install.

## v0.1.0

The first release, on PyPI as `sentinel-observability`.

**What Sentinel does**

- Watches the data and the jobs of a pipeline together, with rule-based and statistical checks driven by a per-dataset contract.
- Groups related symptoms into one incident and asks an LLM for a cause and a fix.
- Runs a fix only after a person approves it, and keeps an audit log you can verify.

**Adapters**

- Plain Python, with `observe_run`.
- dbt, with `sentinel observe-dbt`, on DuckDB, Postgres, Snowflake and BigQuery. Snowflake and BigQuery are tested only against fake drivers, not live accounts.
- Airflow 3, with one last task in the DAG. Approving a re-run clears the task.

**Storage**

- DuckDB by default. Postgres through `SENTINEL_DB_URL`, with `sentinel copy-store` to move history over.

**LLM providers**

- Claude by default. Gemini for development. Any OpenAI-style API: OpenAI, Azure, Groq, OpenRouter, Ollama and vLLM.

**Dashboard and governance**

- A dashboard with a health timeline, an incident feed, action previews and the audit log.
- Approval gates by risk and criticality, with typed confirmation where needed.
- A hash-chained audit log, and 30-day rules for "Not a problem".

**Web app**

- `sentinel web`, a browser app with the screens built in. It needs the `web` extra and no Node.
- An incident list, incident pages with charts and the approval flow, the pipeline flow, the audit log and AI settings.
- Accounts put a name on every decision. With no accounts, a private link opens it. Fixes are approved one at a time.

**Samples**

- `sentinel try` runs the same loop on NYC 311 and the Wikimedia stream.

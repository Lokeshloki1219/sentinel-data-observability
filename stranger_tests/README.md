# Stranger testers

A round of AI testers that know nothing about Sentinel but its link, each with a role and a job,
each in its own throwaway container. They install Sentinel the way a newcomer would, report what
broke or confused them, and three of them plant a fault and check whether Sentinel caught it. The
runner checks "caught" itself and writes one report per round. Design:
`docs/superpowers/specs/2026-12-14-stranger-testers-design.md`.

## One-time setup

1. In the Anthropic Console, create a separate workspace for testers with a monthly spend limit
   (for example 30 dollars), and an API key in it. Put it in this repository's `.env`:
   `STRANGER_ANTHROPIC_API_KEY=...`. Your main key is never passed to a container.
2. Optional: `GEMINI_API_KEY` in `.env` (a free key from Google AI Studio) for Sentinel's own
   reports inside the testers' projects. Without it Sentinel's reports use the stranger key, and
   that cost is not in the round's total.
3. Docker Desktop running. Stop the NYC 311 example first (`docker compose down`); the runner
   refuses to start while something listens on ports 8080 or 8501.

## Run a round

```
python stranger_tests/run_round.py                    # 5 testers, Sentinel from GitHub main
python stranger_tests/run_round.py --testers 2,5      # only the dbt tester and the breaker
python stranger_tests/run_round.py --budget 15        # dollars for the whole round (the default)
python stranger_tests/run_round.py --check-isolation  # prove a container can't see your files
```

The first run builds the `sentinel-stranger:latest` image (a few minutes). Two testers run at a
time (`--parallel`), each with a 45-minute limit (`--minutes`); a full round of five takes two to
three hours. The budget is split by role (builders get two shares) after keeping 1 dollar for the
merge, and each tester is held to its share.

| # | Tester | Job |
|---|---|---|
| 1 | First-timer | From nothing to Sentinel's first incident |
| 2 | dbt on Postgres | A small dbt project on Postgres; plants blank values |
| 3 | Airflow user | Sentinel in their own Airflow DAG; plants half the rows missing |
| 4 | Plain Python | A pandas script calling Sentinel; plants a renamed column |
| 5 | Breaker | Common mistakes; judges whether each error says what to fix |

## What you get

`stranger_tests/rounds/<round>/report.md` (gitignored): a summary line (finished/stuck, faults
planted vs caught, cost), a table per tester with links to its own report and log, the merged
findings ranked blocking, confusing, minor, and any harness problems (such as a Gemini quota
running out). Key values found in the round's files are replaced with `***` before the report is
written, and the report says how many.

Ctrl+C stops the round and removes its containers and network.

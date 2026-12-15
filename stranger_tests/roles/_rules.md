## Rules for this session

You are trying Sentinel, a tool you have never used. All you know about it is the link in
`$SENTINEL_LINK`. Find out how to use it the way any newcomer would: from that link and from what
the tool itself tells you. You install it with the command in `$SENTINEL_INSTALL`.

- Work only inside this container: in `/work` and, for results, in `/out`. Use only public data
  you can download.
- Keep a log in `/out/steps.md` as you go: every step you tried, what happened, and roughly how
  long it took. When something fails, copy the exact command and the exact error.
- Never print environment variables, keys or passwords, and never write them to a file.
- If your job includes planting a fault:
  - Run at least three days of data through your pipeline with Sentinel watching. On a later day,
    plant exactly the one fault your job names, then check whether Sentinel caught it.
  - Keep Sentinel's data under `/out/sentinel-data/`.
  - Write what you planted to `/out/planted.json`, with exactly these keys:
    `{"dataset": "<Sentinel's name for your dataset>", "stage": "<the stage you broke>",
    "column": "<the column>", "day": "YYYY-MM-DD", "store": "/out/sentinel-data/<Sentinel's DuckDB file>"}`
    (`day` is the day of data you broke, not today's date).
  - Save the evidence to `/out/evidence.txt`: the output of Sentinel's own commands or screens
    that shows the incident, or shows that there was none.
- When you are done, or stuck for good, write `/out/report.md` in this form, then stop:

```
# <your role>
Outcome: finished | stuck | stopped at the limit
Setup time: <minutes from nothing to Sentinel's first result>

## Findings
1. <what happened>
   Steps to reproduce: <exact commands>
   Expected: <what you expected instead>
   Severity: blocking | confusing | minor

## Planted fault (only if your job has one)
Fault: <what you planted> in <stage>.<column> on <day>
Caught by Sentinel: yes | no
Evidence: /out/evidence.txt
```

A finding is anything that stopped you, confused you, or that a careful newcomer would trip on.
Blocking means you could not go on without a workaround. Say what you expected; don't guess at
causes inside Sentinel's code.

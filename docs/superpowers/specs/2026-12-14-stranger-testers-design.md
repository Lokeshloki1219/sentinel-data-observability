# Design: stranger testers for Sentinel

Status: draft for approval. Date: 2026-12-14. Base: `main` at `cf3e43f` (PR #13 merged).

## Intent and why

Sentinel is meant to be installed by teams who have never seen it, and there is no such team yet.
Stranger testers stand in for them: AI testers that know nothing about Sentinel but its link, each
given a role and a job, try it the way a newcomer would and report what broke, what confused them
and whether Sentinel caught the problems they planted. The goal is to find what would stop or
confuse a real first user before one arrives.

## Goals

1. A round is started on demand with one command and runs on this machine.
2. Each tester starts with nothing but the link to Sentinel, its role and its job: no repository,
   no CLAUDE.md, no saved memory, no access to the user's files.
3. Five testers by default (number chosen per round), each in its own throwaway container.
4. The three project builders each plant one known fault and record whether Sentinel caught it,
   with evidence, so every round has a hard number ("planted 3, caught 2").
5. One report per round, ranked blocking / confusing / minor, with steps to reproduce each bug.
6. The cost of each round is capped up front and reported at the end.

## Non-goals

- Scheduled rounds (weekly/nightly) and per-PR rounds. On demand first; the runner should not
  rule out a weekly GitHub Actions run later.
- A dashboard tester driving the browser (left out of the first version: cost and flakiness).
- Filing GitHub issues automatically. Findings go to the user as a file.
- Snowflake and BigQuery testers (no accounts in the containers).
- Gemini-driven testers.

## Anti-goals (a failure even if it "works")

- A tester sees anything a stranger wouldn't: the local repository, CLAUDE.md, saved memory,
  the user's home folder or other projects.
- A tester changes anything on the user's machine outside its own container and the round's
  output folder.
- An API key appears in a report, a log or the output folder.
- A round spends more than its cap, or runs on silently after a tester hangs.
- A finding the user can't act on: a bug without the steps that produce it.

## Constraints

- Windows 11 with Docker Desktop (already used by the NYC 311 Airflow example).
- Testers are Claude Code run headless (`claude -p`), billed to a separate Anthropic key used only
  by testers (user's decision): created in the Anthropic Console in its own workspace with a
  monthly spend limit (for example 30 dollars). The user's main key never enters a container. The
  runner reads it as `STRANGER_ANTHROPIC_API_KEY` from the gitignored `.env` and refuses to start
  without it. A tester can read this key (it controls its container) and Sentinel may spend it on
  reports; the workspace limit is the hard cap, `--max-budget-usd` the per-tester one.
- Sentinel's own AI reports in the testers' projects use the user's free Gemini key.
- Sentinel is not on PyPI yet. Testers install it from GitHub now (`pip install
  "git+https://github.com/Lokeshloki1219/sentinel-data-observability@<ref>"`), and from TestPyPI
  once the release work publishes there. The source is chosen per round.
- Keys are read by name only and never printed.

## Approaches considered

- **A. A Claude Code workflow inside this project.** Least new code, but testers run inside the
  project: they could read the repository, CLAUDE.md and saved memory, which breaks "knows
  nothing", and their commands would run on the user's PC.
- **B. A small runner that starts each tester in its own clean container. Chosen.** The only way
  that truly keeps testers ignorant of Sentinel and off the user's files; the same runner can later
  run from GitHub Actions.
- **C. Gemini-driven testers in the same containers.** Free, but needs a hand-written agent loop
  with shell access (a lot of code to secure), is weaker at long setups such as Airflow, and the
  free rate limits would stall five testers at once.

## Decided with the user

- On demand first; scheduled later only if rounds prove useful.
- Each tester gets a link, a role and a job (not only a link, not a problem without a name).
- The five roles, planted faults and report below.
- Approach B.
- A separate, spend-limited Anthropic key for testers.
- Network: testers are kept apart from each other, not from the host (below).

## Design

### What the user does

```
python stranger_tests/run_round.py                    # 5 testers, Sentinel from GitHub main
python stranger_tests/run_round.py --testers 2,5      # only the dbt tester and the breaker
python stranger_tests/run_round.py --source testpypi  # after the release work
python stranger_tests/run_round.py --budget 15        # dollars for the whole round (default below)
```

It prints each tester's progress line by line and ends with the report's path and the round's cost.

### The testers (one role file each, `stranger_tests/roles/`)

| # | Role | Job |
|---|------|-----|
| 1 | First-timer | Follow the README quick start from nothing until Sentinel reports its first incident. |
| 2 | dbt on Postgres | Build a small dbt project on public data loaded into Postgres; have Sentinel watch each build; plant a fault. |
| 3 | Airflow user | Add Sentinel to their own small Airflow pipeline; plant a fault. |
| 4 | Plain Python | A pandas script that calls Sentinel from code; plant a fault. |
| 5 | Breaker | Try what real users get wrong (contract typo, missing column, wrong database address, no AI key, a table over the row cap) and judge whether each error says clearly what to fix. |

A role file says who the tester is, what they want to get done, and the rules below. It never says
how Sentinel works, which commands to run or where its documentation is beyond the link.

Rules every tester gets:
- Work only inside your container. Use public data you can download.
- Builders (2, 3, 4): run at least three days of data through your pipeline; on a later day plant
  exactly one fault (blank values in a column, half the rows missing, or a renamed column, as the
  role file says), then check whether Sentinel caught it. Save the evidence: the output of
  Sentinel's own commands that shows the incident, or its absence. Keep Sentinel's data in
  `/out/sentinel-data/` and write the planted fault (stage, column, day) to `/out/planted.json`.
- The runner checks the "caught" number itself (my call): it opens each builder's Sentinel store
  read-only and looks for an incident on the planted stage on or after the planted day. Where the
  runner's answer and the tester's differ, the report shows both.
- Keep a log of every step: what you tried, what happened, how long it took.
- Write your findings to `/out/report.md` in the fixed form below, then stop.
- Never print environment variables or keys.

### Containers

- One image, `sentinel-stranger:latest`, built by the runner from `stranger_tests/Dockerfile`:
  Python 3.12, Node, Claude Code CLI, git, the Postgres client, curl. Nothing of Sentinel's:
  testers install it themselves, as a stranger would.
- Each tester runs in its own container on a private Docker network for the round, with:
  - `/work`: an empty folder inside the container;
  - `/out`: the only folder shared with the host, `stranger_tests/rounds/<round>/<tester>/`;
  - the role file passed as the prompt;
  - environment: the Anthropic key (for Claude Code), the Gemini key (for Sentinel's reports),
    `SENTINEL_LINK` and the install line for this round's source.
- The dbt tester gets a Postgres container on the same private network, removed with the round.
- The Airflow tester runs Airflow inside its own container (`airflow standalone`), so no tester
  gets access to Docker itself.
- No mounts of the user's home folder, the repository or Docker's socket.
- Network (user's decision): each round gets its own Docker network, so testers can't reach each
  other's containers. Containers can still reach the internet, and on Docker Desktop also the host
  and the home network: the runner warns at start if the NYC 311 example (or anything on its
  ports) is running and asks the user to stop it first. A filter that blocks the host and home
  network is left for scheduled rounds.
- Claude Code runs as `claude -p <role> --permission-mode bypassPermissions --output-format json
  --max-budget-usd <share>`. Bypassing permissions is safe here only because the container is the
  boundary.

### Limits and scheduling (my calls)

- Testers run on Claude Sonnet 5.5 (`--model claude-sonnet-5-5`), the cheaper current model; the
  final merge call uses the same model.
- Round budget: default 15 dollars, to be revised after the first measured round. 1 dollar is kept
  for the merge call; the rest is split by weight, builders (2, 3, 4) two shares each, the
  first-timer and the breaker one share each, passed to each tester as `--max-budget-usd`.
- Two testers run at a time by default (`--parallel`), so one laptop holds at most two sessions plus
  Postgres or Airflow, and the free Gemini key isn't shared five ways. A full round of five takes
  about two to three hours.
- Time limit per tester: default 45 minutes; the runner stops the container when it passes.
- A tester that hits either limit is reported as "stopped at the limit", with its log up to then.
- A run-out Gemini quota is reported under "harness problems", apart from Sentinel's findings.

### The report (`stranger_tests/rounds/<date-time>/report.md`)

Each tester's `/out/report.md` has a fixed form: role, outcome (finished / stuck / stopped at the
limit), setup time, a numbered list of findings (what happened, the steps to reproduce, what was
expected, severity: blocking / confusing / minor), and for builders the planted fault, the day,
whether Sentinel caught it and the evidence file.

The runner then makes one last headless Claude call in a container with only the testers' reports
mounted, and merges them into the round's report:
- a summary line: testers finished / stuck, faults planted vs caught, the round's cost;
- findings merged across testers (the same problem found twice is listed once, with both testers);
- ranked blocking, then confusing, then minor;
- per tester: setup time, outcome, link to its own report and log.

Cost: summed from each `claude -p` JSON result's cost field and printed with the report.

### Keeping keys out

Keys reach containers only as environment variables. Before the runner writes the final report, it
scans everything under the round's folder for the key values and replaces them with `***`, and it
says so if it found any.

### Where it lives

- `stranger_tests/` at the top of the repository: `run_round.py`, `Dockerfile`, `roles/*.md`, a
  README on how to run a round.
- `stranger_tests/rounds/` is gitignored: rounds stay on this machine unless the user commits one.
- The runner uses the Python standard library and the `docker` command line only; no new
  dependency for Sentinel itself.

### Place in the roadmap (my call)

Build it after the tidy-up PR and before the release work. Its first rounds test the GitHub
install; once the release work publishes to TestPyPI, rounds check that copy before the real
PyPI upload. It replaces "first real users" as the way to learn what newcomers need, until real
users appear.

## Left to the builder

- The exact wording of the role files, within the rules above.
- Image details, progress output, the report's layout within the fixed form.
- How the runner detects a hung tester beyond the time limit.

## Verification

- A dry round with one tester and a 1-dollar budget completes, writes its report, and reports its
  cost.
- From inside a tester's container: the repository, the user's home folder and Docker's socket are
  not reachable, and the user's main Anthropic key is not in the environment; a check script
  proves it in the first round.
- A planted fake key value in a tester's output is replaced with `***` in the round's folder.
- A tester that runs past its time limit is stopped and reported as such.
- One full round of five on GitHub `main`; the user reads the report.

# Stranger testers Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One command (`python stranger_tests/run_round.py`) runs a round of AI testers, each a headless Claude Code session in its own clean container that knows only Sentinel's link, its role and its job, and writes one ranked report with "planted N, caught M" and the round's cost.

**Architecture:** A small standard-library runner on the host drives the `docker` CLI. Pure logic (settings, budget split, container arguments, the caught check, key redaction, cost parsing) lives in small modules with unit tests that need no Docker; `run_round.py` only wires them together. Each tester runs `claude -p` in a throwaway container whose only host folder is its own `/out`; a last container with only the testers' reports merges them.

**Tech Stack:** Python 3.11+ standard library, `duckdb` (already a Sentinel dependency, read-only use for the caught check), the `docker` CLI on Docker Desktop for Windows, Claude Code CLI inside the image, pytest.

**Spec:** `docs/superpowers/specs/2026-12-14-stranger-testers-design.md` (branch `docs/stranger-testers`). Read it before starting.

**Branch:** cut `feat/stranger-testers` from `origin/main` (currently `e506b2f`), not from a local branch: `S:\Sentinel` is 56 commits behind `main`.

## Global Constraints

- Runner: standard library plus the `docker` command line; no new dependency in `pyproject.toml`. `duckdb` may be imported because Sentinel already depends on it.
- `stranger_tests/` is not part of the wheel (`packages = ["sentinel"]` already excludes it); `stranger_tests/rounds/` is gitignored.
- Tester key: read as `STRANGER_ANTHROPIC_API_KEY` from the gitignored `.env`; the runner refuses to start without it. The user's main `ANTHROPIC_API_KEY` never enters a container. Sentinel's own reports use `GEMINI_API_KEY`.
- Keys are read by name only and never printed; everything under the round folder is scanned and key values replaced with `***` before the report is written.
- Containers: no mounts of the user's home folder, the repository or Docker's socket. The only host mount is `/out` = `stranger_tests/rounds/<round>/<tester>/` (the merge container also gets the testers' reports read-only).
- Each round gets its own Docker network; testers can't reach each other.
- Claude Code runs as `claude -p <prompt> --permission-mode bypassPermissions --output-format json --max-budget-usd <share> --model claude-sonnet-5-5`.
- Defaults: 5 testers, budget 15 dollars per round, 1 dollar kept for the merge call, builders (2, 3, 4) weigh 2 shares and testers 1 and 5 weigh 1, `--parallel 2`, 45 minutes per tester.
- Install source per round: `github` (default) installs `"sentinel-observability[all] @ git+https://github.com/Lokeshloki1219/sentinel-data-observability@<ref>"` with ref default `main`; `testpypi` is accepted later (Task 2 makes it an error until then).
- `SENTINEL_LINK` given to testers: `https://github.com/Lokeshloki1219/sentinel-data-observability`.
- Before a round, warn and stop if something listens on `127.0.0.1:8080` or `127.0.0.1:8501` (the NYC 311 example's Airflow and dashboard).
- Line length 120 (ruff); tests under `tests/`.

## Review Focus

- **The tester's Sentinel was built with a newer DuckDB than the host venv.** The caught check must not crash the round: it reports "could not check: <error>" and the report shows the tester's own answer. Test: `test_caught_unreadable_store` (Task 2).
- **A tester never writes `planted.json`, or writes it malformed.** Expected: "no planted fault recorded" for that tester, the round goes on, and it counts as planted 0. Test: `test_read_planted_missing_or_bad` (Task 2).
- **A key value appears in a log line that's split across JSON escaping** (for example inside Claude's JSON output). Redaction works on raw file text, so a plain occurrence is replaced in every text file, binary files are skipped, and the count is reported. Test: `test_redact_tree_replaces_and_counts` (Task 2).
- **The round is interrupted (Ctrl+C) or a tester hangs.** Expected: every container, the Postgres container and the round network are removed; the hung tester is stopped at the limit and reported as such. Test: `test_cleanup_runs_on_interrupt` (Task 5) plus the time-limit check in Task 6.
- **`claude -p` exits without JSON (crash, out of budget mid-stream).** Expected: cost counted as unknown (not 0) and shown as such, outcome "stopped". Test: `test_parse_result_without_json` (Task 3).

---

## File Structure

| File | Responsibility |
|---|---|
| `stranger_tests/__init__.py` | empty; makes the folder importable from tests |
| `stranger_tests/settings.py` | `.env` reading, the role table, budget split, install line |
| `stranger_tests/checks.py` | the caught check, `planted.json` reading, key redaction, busy-port warning |
| `stranger_tests/containers.py` | `docker run` arguments, network and Postgres lifecycle, running one tester with a time limit, cleanup |
| `stranger_tests/results.py` | parsing `claude -p` JSON, the round summary numbers, the final report assembly |
| `stranger_tests/run_round.py` | command line and orchestration only |
| `stranger_tests/Dockerfile` | the `sentinel-stranger:latest` image |
| `stranger_tests/roles/_rules.md` | rules every tester gets (appended to each role) |
| `stranger_tests/roles/1-first-timer.md` … `5-breaker.md` | one role each |
| `stranger_tests/roles/merge.md` | the merge call's prompt |
| `stranger_tests/check_isolation.sh` | proof, run inside a tester container, that it can't see what it shouldn't |
| `stranger_tests/README.md` | how to run a round, what it costs, what the user must set up |
| `tests/test_stranger_runner.py` | unit tests for all four modules |
| `.gitignore` | add `stranger_tests/rounds/` |

---

### Task 1: Settings: `.env`, roles, budget, install line

**Files:**
- Create: `stranger_tests/__init__.py`, `stranger_tests/settings.py`
- Modify: `.gitignore` (add `stranger_tests/rounds/`)
- Test: `tests/test_stranger_runner.py`

**Interfaces:**
- Produces:
  - `read_env(path: Path) -> dict[str, str]`: `KEY=value` lines; skips blanks and `#` comments; strips one pair of matching quotes; a missing file gives `{}`.
  - `@dataclass(frozen=True) class Role: id: int; slug: str; name: str; weight: int; builder: bool; needs_postgres: bool`
  - `ROLES: dict[int, Role]` with ids 1–5: `first-timer` (1, not builder), `dbt-postgres` (2, builder, needs_postgres), `airflow` (3, builder), `plain-python` (4, builder), `breaker` (5, weight 1). Builders weigh 2.
  - `split_budget(total: float, ids: list[int], reserve: float = 1.0) -> dict[int, float]`: `(total - reserve)` split by weight, each share floored to cents; raises `ValueError` if `total <= reserve` or an id is unknown.
  - `install_line(source: str, ref: str = "main") -> str`; raises `ValueError` for anything but `"github"` (message names `testpypi` as not available yet).
  - `REPO_URL = "https://github.com/Lokeshloki1219/sentinel-data-observability"`

- [ ] **Step 1: Write the failing tests**

```python
from stranger_tests.settings import read_env, split_budget, install_line, ROLES

def test_read_env(tmp_path):
    p = tmp_path / ".env"
    p.write_text('# c\nSTRANGER_ANTHROPIC_API_KEY="sk-x"\n\nGEMINI_API_KEY=g\n')
    assert read_env(p) == {"STRANGER_ANTHROPIC_API_KEY": "sk-x", "GEMINI_API_KEY": "g"}
    assert read_env(tmp_path / "missing") == {}

def test_split_budget_default_round():
    assert split_budget(15, [1, 2, 3, 4, 5]) == {1: 1.75, 2: 3.5, 3: 3.5, 4: 3.5, 5: 1.75}

def test_split_budget_two_testers_floors_to_cents():
    assert split_budget(15, [2, 5]) == {2: 9.33, 5: 4.66}

def test_split_budget_rejects():
    for args in ((1, [1]), (15, [9])):
        with pytest.raises(ValueError):
            split_budget(*args)

def test_install_line():
    assert install_line("github") == (
        'pip install "sentinel-observability[all] @ '
        'git+https://github.com/Lokeshloki1219/sentinel-data-observability@main"')
    with pytest.raises(ValueError, match="testpypi"):
        install_line("testpypi")

def test_roles():
    assert [r.id for r in ROLES.values() if r.builder] == [2, 3, 4]
    assert [r.id for r in ROLES.values() if r.needs_postgres] == [2]
```

- [ ] **Step 2:** Run `pytest tests/test_stranger_runner.py -v`. Expected: FAIL, `ModuleNotFoundError: stranger_tests`.
- [ ] **Step 3:** Implement `stranger_tests/settings.py` with the interfaces above; add `stranger_tests/rounds/` to `.gitignore`.
- [ ] **Step 4:** Run the tests. Expected: PASS. Run `ruff check stranger_tests tests/test_stranger_runner.py`: clean.
- [ ] **Step 5: Commit** `feat(stranger-tests): settings, role table and budget split`

---

### Task 2: Checks: caught, planted, redaction, busy ports

**Files:**
- Create: `stranger_tests/checks.py`
- Test: `tests/test_stranger_runner.py`

**Interfaces:**
- Consumes: nothing from Task 1.
- Produces:
  - `@dataclass(frozen=True) class Planted: dataset: str; stage: str; column: str; day: date; store: str` (`store` is the DuckDB path inside the container, under `/out/`).
  - `read_planted(out_dir: Path) -> Planted | None`: reads `out_dir/"planted.json"` (keys `dataset`, `stage`, `column`, `day` as `YYYY-MM-DD`, `store`); `None` when missing, malformed, or `store` not under `/out/`.
  - `@dataclass(frozen=True) class Catch: caught: bool | None; detail: str` (`None` = could not check).
  - `caught(out_dir: Path, planted: Planted) -> Catch`: maps `planted.store` from `/out/...` to `out_dir/...`, opens it with `duckdb.connect(path, read_only=True)`, and counts incidents where `incidents.dataset = planted.dataset AND incidents.stage = planted.stage` joined to `runs` on `run_id` with `CAST(runs.period_end AS DATE) >= planted.day`. `detail` names the count and the first incident id. Any exception gives `Catch(None, "could not check: <ExceptionType>: <message>")`.
  - `redact_tree(folder: Path, secrets: list[str]) -> int`: replaces every non-empty secret with `***` in each file that decodes as UTF-8; skips files that don't; returns the number of replacements.
  - `busy_ports(ports: tuple[int, ...] = (8080, 8501)) -> list[int]`: ports on `127.0.0.1` that accept a TCP connection within 0.5 s.

- [ ] **Step 1: Write the failing tests.** Build the store fixture with `duckdb` directly: tables `incidents(incident_id, dataset, stage, run_id, status, data JSON)` and `runs(run_id, dataset, day, fault_injected, rerun_of, period_end TIMESTAMPTZ)`, the column names `SentinelStore` uses.

```python
def test_caught_after_planted_day(tmp_path):
    store = make_store(tmp_path / "sentinel-data" / "s.duckdb",
                       runs=[("r1", "orders", "2026-11-02"), ("r2", "orders", "2026-11-04")],
                       incidents=[("i1", "orders", "cleaned", "r2")])
    p = Planted("orders", "cleaned", "amount", date(2026, 11, 3), "/out/sentinel-data/s.duckdb")
    assert caught(tmp_path, p).caught is True

def test_not_caught_when_incident_before_day_or_other_stage(tmp_path): ...  # both cases -> caught is False

def test_caught_unreadable_store(tmp_path):
    (tmp_path / "bad.duckdb").write_bytes(b"not a database")
    c = caught(tmp_path, Planted("orders", "cleaned", "x", date(2026, 11, 3), "/out/bad.duckdb"))
    assert c.caught is None and c.detail.startswith("could not check:")

def test_read_planted_missing_or_bad(tmp_path):
    assert read_planted(tmp_path) is None
    (tmp_path / "planted.json").write_text("{not json")
    assert read_planted(tmp_path) is None
    (tmp_path / "planted.json").write_text(json.dumps(
        {"dataset": "d", "stage": "s", "column": "c", "day": "2026-11-03", "store": "/etc/x"}))
    assert read_planted(tmp_path) is None  # store outside /out

def test_redact_tree_replaces_and_counts(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "log.txt").write_text("key=sk-secret and sk-secret")
    (tmp_path / "img.bin").write_bytes(b"\xff\xfe\x00sk-secret")
    assert redact_tree(tmp_path, ["sk-secret", ""]) == 2
    assert "sk-secret" not in (tmp_path / "a" / "log.txt").read_text()

def test_busy_ports_finds_a_listener():
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
        assert busy_ports((port,)) == [port]
```

- [ ] **Step 2:** Run them. Expected: FAIL on import.
- [ ] **Step 3:** Implement `stranger_tests/checks.py`.
- [ ] **Step 4:** Run the tests and ruff. Expected: PASS, clean.
- [ ] **Step 5: Commit** `feat(stranger-tests): caught check, planted fault, key redaction`

---

### Task 3: Results: `claude -p` output and the round summary

**Files:**
- Create: `stranger_tests/results.py`
- Test: `tests/test_stranger_runner.py`

**Interfaces:**
- Consumes: `Catch`, `Planted` (Task 2); `Role` (Task 1).
- Produces:
  - `@dataclass class TesterResult: role: Role; outcome: str; minutes: float; cost: float | None; planted: Planted | None; catch: Catch | None` where `outcome` is one of `"finished"`, `"stuck"`, `"stopped at the limit"`, `"stopped"`.
  - `parse_claude_json(stdout: str) -> tuple[float | None, bool]`: the last line that parses as a JSON object; returns `(total_cost_usd, is_error)`; `(None, True)` when no line parses.
  - `summary_line(results: list[TesterResult], merge_cost: float | None) -> str`: e.g. `"5 testers: 4 finished, 1 stuck. Faults planted 3, caught 2 (1 could not be checked). Cost 13.42 dollars."`; an unknown cost makes the total read `"at least 12.10 dollars (1 cost unknown)"`.
  - `harness_problems(log_text: str) -> list[str]`: `"Gemini quota ran out"` when the log contains `RESOURCE_EXHAUSTED` or `429` next to `generativelanguage`; these are listed apart from Sentinel's findings, as the spec asks.
  - `assemble_report(summary: str, results: list[TesterResult], merged_md: str, redactions: int, harness: list[str]) -> str`: summary first, a per-tester table (role, outcome, minutes, cost, planted/caught with the runner's detail, links to the tester's own `report.md` and `log.txt`, where the tester states its own answer), then the merged findings, then "Harness problems" when any, then `"Key values removed from round files: N"` when N > 0.

- [ ] **Step 1: Write the failing tests** `test_parse_result_with_cost` (a stdout whose last line is `{"type":"result","total_cost_usd":1.23,"is_error":false}` → `(1.23, False)`), `test_parse_result_without_json` (`"Killed\n"` → `(None, True)`), `test_summary_line_counts` (three builders: caught True, False, None; one first-timer stuck; costs 1.0, 2.0, None, 0.5, merge 0.25 → the exact string `"4 testers: 3 finished, 1 stuck. Faults planted 3, caught 1 (1 could not be checked). Cost at least 3.75 dollars (1 cost unknown)."`), `test_report_mentions_redactions`, `test_harness_problems_gemini_quota`.
- [ ] **Step 2:** Run. Expected: FAIL on import.
- [ ] **Step 3:** Implement `stranger_tests/results.py`.
- [ ] **Step 4:** Run tests and ruff. Expected: PASS.
- [ ] **Step 5: Commit** `feat(stranger-tests): parse tester results and build the round summary`

---

### Task 4: Image, roles and the isolation check

**Files:**
- Create: `stranger_tests/Dockerfile`, `stranger_tests/roles/_rules.md`, `roles/1-first-timer.md`, `2-dbt-postgres.md`, `3-airflow.md`, `4-plain-python.md`, `5-breaker.md`, `roles/merge.md`, `stranger_tests/check_isolation.sh`
- Test: `tests/test_stranger_runner.py` (`test_role_files_name_no_commands`)

**Interfaces:**
- Produces: image `sentinel-stranger:latest`; user `tester` (uid 1000) owning `/work`; entry folder `/work`. Role files named `<id>-<slug>.md` matching `ROLES`.

- [ ] **Step 1: Write the failing test** `test_role_files_name_no_commands`: for every role file and `_rules.md`, the text exists, mentions `$SENTINEL_LINK` or "the link", and contains none of `sentinel try`, `observe_run`, `observe-dbt`, `sentinel_airflow`, `docs/` (roles must not tell testers how Sentinel works). `merge.md` must mention `blocking`, `confusing`, `minor`.
- [ ] **Step 2:** Run. Expected: FAIL (files missing).
- [ ] **Step 3: Write the files.**
  - Dockerfile: `python:3.12-slim`; apt `git curl postgresql-client nodejs npm`; `npm install -g @anthropic-ai/claude-code`; create user `tester` (Claude Code refuses `bypassPermissions` as root); `WORKDIR /work`; nothing of Sentinel's.
  - `_rules.md`: the spec's "Rules every tester gets", word for word in meaning, including the exact `/out/planted.json` keys from Task 2 (`dataset`, `stage`, `column`, `day`, `store`), "keep Sentinel's data under `/out/sentinel-data/`", "write `/out/report.md` in this form" with the spec's fixed form, and "never print environment variables or keys". It names the install line only as `$SENTINEL_INSTALL`.
  - Role files: who the tester is and what they want done, per the spec's table; builders name their one fault (2: blank values in a column, 3: half the rows missing, 4: a renamed column). Tester 2 is told a Postgres server is reachable at `$PGHOST` with `$PGUSER`/`$PGPASSWORD`/`$PGDATABASE`.
  - `merge.md`: merge the reports in `/in/*/report.md` into `/out/merged.md`: the same problem listed once with every tester that found it, ranked blocking, confusing, minor, each with its steps to reproduce; don't invent findings.
  - `check_isolation.sh`: prints `PASS`/`FAIL` lines for: no `/var/run/docker.sock`; the `sha256` of `$ANTHROPIC_API_KEY` equals `$EXPECTED_KEY_SHA` (the runner passes the stranger key's hash, so this proves the main key isn't the one inside; never print either); `/out` is the only bind mount in `/proc/mounts`; no `.git` above `/work`. Exit code 1 on any FAIL.
- [ ] **Step 4:** Run the test: PASS. Then `docker build -t sentinel-stranger:latest stranger_tests` succeeds and `docker run --rm sentinel-stranger:latest claude --version` prints a version.
- [ ] **Step 5: Commit** `feat(stranger-tests): tester image, role files and isolation check`

---

### Task 5: Containers: arguments, network, Postgres, time limit, cleanup

**Files:**
- Create: `stranger_tests/containers.py`
- Test: `tests/test_stranger_runner.py`

**Interfaces:**
- Consumes: `Role` (Task 1), `parse_claude_json`, `TesterResult` (Task 3).
- Produces:
  - `tester_args(round_id: str, role: Role, out_dir: Path, network: str, env: dict[str, str], prompt: str, budget: float) -> list[str]`: the full `docker run` argument list: `--rm --name stranger-<round_id>-<role.id> --network <network> -v <out_dir>:/out -e NAME` for each env name (values passed through the subprocess environment, never on the command line), image, then `claude -p <prompt> --permission-mode bypassPermissions --output-format json --max-budget-usd <budget> --model claude-sonnet-5-5`.
  - `class Round:` context manager owning the round's resources: `__enter__` creates network `stranger-<round_id>`; `start_postgres(password: str) -> str` starts `postgres:17` named `stranger-<round_id>-pg` on that network and returns its host name; `__exit__` (also on `KeyboardInterrupt`) runs `docker rm -f` on every container it started and `docker network rm`.
  - `run_tester(args: list[str], env: dict[str, str], minutes: int, log: Path) -> tuple[str, str]`: runs `docker` with `subprocess.run(..., timeout=minutes*60)`, writes stdout and stderr to `log`; returns `(stdout, outcome)` where a timeout runs `docker kill <name>` and gives outcome `"stopped at the limit"`.
  - All `docker` calls go through one `_docker(*args, env=None, timeout=None) -> subprocess.CompletedProcess` so tests can patch it.

- [ ] **Step 1: Write the failing tests**

```python
def test_tester_args_mount_only_out(tmp_path):
    args = tester_args("r1", ROLES[1], tmp_path, "stranger-r1", {"ANTHROPIC_API_KEY": "sk-x"}, "do it", 1.75)
    mounts = [args[i + 1] for i, a in enumerate(args) if a == "-v"]
    assert mounts == [f"{tmp_path}:/out"]
    assert "sk-x" not in " ".join(args)                     # values travel in the env, not argv
    assert "/var/run/docker.sock" not in " ".join(args)
    assert args[-8:] == ["--permission-mode", "bypassPermissions", "--output-format", "json",
                         "--max-budget-usd", "1.75", "--model", "claude-sonnet-5-5"]

def test_cleanup_runs_on_interrupt(monkeypatch):
    calls = []
    monkeypatch.setattr(containers, "_docker", lambda *a, **k: calls.append(a) or ok())
    with pytest.raises(KeyboardInterrupt):
        with Round("r1") as rnd:
            rnd.start_postgres("pw")
            raise KeyboardInterrupt
    assert ("rm", "-f", "stranger-r1-pg") in calls and ("network", "rm", "stranger-r1") in calls

def test_run_tester_timeout_kills(monkeypatch, tmp_path): ...  # _docker raises TimeoutExpired on run -> outcome "stopped at the limit", a ("kill", name) call made
```

- [ ] **Step 2:** Run. Expected: FAIL on import.
- [ ] **Step 3:** Implement `stranger_tests/containers.py`.
- [ ] **Step 4:** Run tests and ruff. Expected: PASS.
- [ ] **Step 5: Commit** `feat(stranger-tests): container arguments, round network, time limit and cleanup`

---

### Task 6: `run_round.py`, README and the dry round

**Files:**
- Create: `stranger_tests/run_round.py`, `stranger_tests/README.md`
- Test: `tests/test_stranger_runner.py` (`test_refuses_without_stranger_key`, `test_refuses_when_ports_busy`)

**Interfaces:**
- Consumes: everything above.
- Produces: `main(argv: list[str] | None = None) -> int` with options `--testers 1,2,3,4,5`, `--budget 15`, `--parallel 2`, `--minutes 45`, `--source github`, `--ref main`, `--check-isolation` (runs `check_isolation.sh` in one container instead of a round). The first line inserts the repository root on `sys.path` so `python stranger_tests/run_round.py` works.

Flow (one sentence each, in order): read `.env` from the repository root; refuse with exit 2 and a message naming `STRANGER_ANTHROPIC_API_KEY` if it is missing; refuse with exit 2 if `busy_ports()` finds something (message names the NYC 311 example); round id = local time `YYYYMMDD-HHMM`; build the image if missing; open `Round`; start Postgres when a selected role needs it (random password from `secrets.token_urlsafe(16)`, added to the secrets list); run testers with a `ThreadPoolExecutor(parallel)`, each with env `ANTHROPIC_API_KEY` (= the stranger key), `GEMINI_API_KEY`, `SENTINEL_LINK`, `SENTINEL_INSTALL` and the PG variables for tester 2, printing one progress line per start and finish; for builders read `planted.json` and run `caught`; collect `harness_problems` from each log; outcome is `"finished"` if `report.md` exists and Claude didn't report an error, else `"stuck"` (keep `"stopped at the limit"`); run the merge container with every tester's folder mounted read-only under `/in` and a fresh `/out`, budget = the reserve; `redact_tree` over the round folder with every secret; write `report.md` with `assemble_report`; print its path and the summary line; return 0.

- [ ] **Step 1: Write the failing tests** `test_refuses_without_stranger_key` (empty `.env` via monkeypatched root → `main([])` returns 2, no `_docker` call made) and `test_refuses_when_ports_busy`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement `run_round.py`; write the README: what a round is, the one-time setup (a separate Anthropic key in its own Console workspace with a monthly limit such as 30 dollars, put in `.env` as `STRANGER_ANTHROPIC_API_KEY`; Docker Desktop running; stop the NYC 311 example), the commands from the spec's "What the user does", the default cost and time, and where reports go.
- [ ] **Step 4:** Run the whole test file and ruff: PASS, clean.
- [ ] **Step 5: Isolation proof (needs the user's stranger key in `.env`).** Run `python stranger_tests/run_round.py --check-isolation`. Expected: only `PASS` lines, exit 0.
- [ ] **Step 6: Dry round.** Run `python stranger_tests/run_round.py --testers 1 --budget 2 --minutes 20`. Expected: a `stranger_tests/rounds/<id>/report.md` with the summary line and a cost; then plant a fake key value in the tester's log and rerun `redact_tree` to see it replaced. Then run `--testers 1 --minutes 1` once and check the report says "stopped at the limit" and no `stranger-*` container or network is left (`docker ps -a`, `docker network ls`).
- [ ] **Step 7: Commit** `feat(stranger-tests): run a round with one command`

---

### Task 7: First full round (the user reads the report)

- [ ] **Step 1:** With the user's go-ahead (it spends up to 15 dollars of the stranger key), run `python stranger_tests/run_round.py`.
- [ ] **Step 2:** Give the user the report path, the summary line and the three most serious findings. Don't commit the round folder unless they ask.
